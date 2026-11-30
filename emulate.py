# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Run ARM Mach-O code with a partial iOS user-mode ABI."""
import argparse
import array
import base64
import ctypes
import errno
import fcntl
import io
import json
import math
import mmap
import os
import plistlib
import select
import socket
import stat
import struct
import sys
import time
from collections import Counter, deque
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5
from xml.parsers.expat import ExpatError

from unicorn import (
    Uc, UcError, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_CODE, UC_HOOK_INTR,
    UC_HOOK_MEM_INVALID, UC_PROT_ALL, UC_PROT_EXEC, UC_PROT_READ, UC_PROT_WRITE,
)
from unicorn.arm_const import (
    UC_CPU_ARM_CORTEX_A9, UC_ARM_REG_C1_C0_2, UC_ARM_REG_CPSR, UC_ARM_REG_FPEXC,
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_SP,
    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R4,
    UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7, UC_ARM_REG_R8, UC_ARM_REG_R9,
    UC_ARM_REG_R10, UC_ARM_REG_R11, UC_ARM_REG_R12,
)

import guest_clock
import guest_profile
from display_frame import DisplayFrame
from event_queue import DARWIN_NSIG, EventQueue, EventWait, KEVENT32, KEVENT64
from firmware_profile import (
    BOARD_PROFILE, CAPABILITIES, IOS5, IOS6, SYSTEM_VERSION, ios6_board_capabilities, read_firmware_profile,
)
from guest_audio_queue import GuestAudioQueue
from guest_files import RECORD_LOCK_END, RECORD_LOCK_EOF, GuestDirectory, GuestFiles, RecordLock
from guest_gles import GuestGLES
from guest_interfaces import interface_list
from guest_installation import (
    INSTALL_MESSAGE, INSTALL_SERVICE, XPC_CONNECT, XPC_MESSAGE, GuestInstallation,
    installation_xpc_data, installation_xpc_message,
)
from guest_input import EVENT_RECORD, GRAPHICS_EVENT_MESSAGE, SYSTEM_APP_EVENT_SERVICE, SYSTEM_EVENT_SERVICE, GuestInput
from guest_icons import seed_icon_cache
from guest_key_store import KEY_STORE_PATH, GuestKeyStore
from guest_launch import LAUNCH_SOCKET
from guest_memory import (
    FileView, MachMemoryEntry, RemapBacking, SharedDescriptor, SharedMemory, mappings_after_unmap,
)
from guest_notify import GuestNotify, NOTIFY_SERVICE
from guest_wallpaper_bridge import WALLPAPER_NOTIFICATION
from guest_plist15 import dumps as dumps_plist15, loads as loads_plist15
from guest_power import (
    ADD_INTEREST, ADD_MATCHING_NOTIFICATION, BATTERY_CLASS, GET_PROPERTIES, POWER_ROOT, THERMAL_PROFILE,
    Battery, GuestPower, add_battery_arguments,
)
from guest_openal import GuestOpenAL
from guest_photo_privacy import (ADDRESS_BOOK_APPLICATIONS, ADDRESS_BOOK_SERVICE, ASSETSD_PROCESS, CAMERA_PROCESS, PHOTOS_PROCESS, SETTINGS_PHOTOS_PROCESS, SANDBOX_CHECK, TCC_SERVICE, XPC_REPLY,
                                 GuestPhotoPrivacy, entitled_services, guest_privacy_service, photos_database_write_result)
from guest_render import prepare_ios6_renderer, verify_ios6_cache
from guest_second_core import FIRST_CORE_QUANTUM, RENDER_SERVER_THREAD, second_core_for
from guest_status_bar import STATUS_BAR_GET_DATA, STATUS_BAR_POST_DATA, STATUS_BAR_SERVICE
from guest_uikit_window import install_uikit_window_capture
from guest_dns import DNS_PATH, open_resolver
from guest_trust import (ERR_SEC_NOT_AVAILABLE, ERR_SEC_UNIMPLEMENTED, MAX_TRUST_BYTES, SECURITY_SERVICE,
                         TRUST_EVALUATE, TRUST_REPLY, TRUST_REQUEST, TrustService, firmware_anchors, read_trust_anchor)
from guest_socket import (AF_INET, AF_INET6, AF_LOCAL, MSG_DONTWAIT, NONBLOCK, LocalSocket, NetworkSocket,
                          SocketWait, guest_message_flags, host_message_flags, pack_address, socket_address)
from guest_surfaces import BGRA, SURFACE_CLASS, GuestSurfaces
from guest_webbookmarks import BOOKMARKS_SERVICE, GuestWebBookmarks
from guest_wifi import GuestWiFi, WIFI_SERVICE
from guest_configd import GuestConfigd, CONFIGD_SERVICE
from guest_sc_helper import (GuestSystemConfigurationHelper, SERVICE as SC_HELPER_SERVICE,
                             seed_host_wifi_service)
from guest_workspace import SETTINGS, SETTINGS_PROGRAM, WORKSPACE_SERVICE, GuestWorkspace
from macho import MH_DYLINKER, MH_EXECUTE, PAGE, read_image
from mobile_display import DISPLAY_CLASS, DISPLAY_NOTIFY_PORT, IO_NOTIFICATION, IO_NOT_SUPPORTED, MobileDisplay

REG_ARGS = (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
            UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6)
ARM_THREAD_STATE = (*REG_ARGS, UC_ARM_REG_R7, UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10,
                    UC_ARM_REG_R11, UC_ARM_REG_R12, UC_ARM_REG_SP, UC_ARM_REG_LR,
                    UC_ARM_REG_PC, UC_ARM_REG_CPSR)
COMMPAGE = 0x40000000
COMMPAGE_IOS6 = 0xFFFF1000
STACK_TOP = 0x2FD00000
STACK_SIZE = 1024 * 1024
MAPPING_START = 0x50000000
MAPPING_END = 0x70000000
WORKER_STACK_SIZE = 512 * 1024
MAX_WORKERS = 512
THREAD_QUANTUM = 250_000
TOUCH_SEPARATION = 0.05  # seconds between the guest taking a touch's beginning and being sent the rest
FD_LIMIT = 256
STAT64_SIZE = 108
DIRTY_TRACKED = 0x1
DIRTY_ALLOWS_IDLE_EXIT = 0x2
DIRTY_IS_DIRTY = 0x4
PTHREAD_START_CUSTOM = 0x01000000
PTHREAD_MUTEX_FIRSTFIT = 0x80
PTHREAD_SEQ_MASK = 0xFFFFFF00
PTHREAD_SEQ_INC = 0x100
PTHREAD_MUTEX_GRANTED = 0x03  # PTH_RWL_KBIT | PTH_RWL_EBIT
PTHREAD_MUTEX_PREPOST = 0x04
PTHREAD_RW_WRITER_PENDING = 0x04
PTHREAD_RW_OVERLAP = 0x40
PTHREAD_RW_SAVED_WAITERS = 0x1c
CV_CLEARED = 0x01
CV_PREPOSTED = 0x02
KERN_INVALID_VALUE = 18
KERN_OPERATION_TIMED_OUT = 49
NDR = b'\0\0\0\0\1\0\0\0'
MSG_HEADER = struct.Struct('<5Ii')
HOST_PORT = 0x103
TASK_PORT = 0x10B
THREAD_PORT = 0x10F
BOOTSTRAP_PORT = 0x113
SYSTEM_CLOCK_PORT = 0x117
CALENDAR_CLOCK_PORT = 0x11B
IO_MASTER_PORT = 0x11F
IO_NO_DEVICE = 0xe00002c0
IO_BAD_ARGUMENT = 0xe00002c2
NOTIFY_PORT = 0x123
TASK_NAME_PORT = 0x127
LAUNCH_SERVICES_DAEMON = '/usr/libexec/lsd'
LAUNCH_SERVICES_PORT = b'com.apple.lsd'
LAUNCH_SERVICES_STORE = '/var/mobile/Library/Caches/com.apple.LaunchServices-045.csstore'
LAUNCH_SERVICES_GET_STORE = 14007
VIRTUAL_PLATFORM_UUID = uuid5(NAMESPACE_URL, "portquarry:virtual-device:iPhone3,1").bytes
DEVICE_TREE = {
    b'IODeviceTree:/': {b'model': b'iPhone3,1\0', b'compatible': b'N90AP\0iPhone3,1\0AppleARM\0'},
    b'IODeviceTree:/chosen': {b'display-rotation': bytes(4), b'display-scale': bytes(4)},
}
MACH_SEND = 0x01
MACH_RECEIVE = 0x02
MACH_RECEIVE_LARGE = 0x04
MACH_SEND_TIMEOUT = 0x10
MACH_SEND_NOTIFY = 0x80
MACH_RECEIVE_TIMEOUT = 0x100
MACH_SEND_INVALID_DATA = 0x10000002
MACH_SEND_INVALID_DEST = 0x10000003
MACH_SEND_TIMED_OUT = 0x10000004
MACH_SEND_INVALID_REPLY = 0x10000009
MACH_SEND_INVALID_MEMORY = 0x1000000C
MACH_SEND_NO_BUFFER = 0x1000000D
MACH_RCV_INVALID_NAME = 0x10004002
MACH_RCV_TIMED_OUT = 0x10004003
MACH_RCV_TOO_LARGE = 0x10004004
MACH_RCV_INVALID_DATA = 0x10004008
MACH_RCV_PORT_DIED = 0x10004009
MACH_RCV_INVALID_TRAILER = 0x1000400F
MACH_TRAILER_SIZES = {0: 2, 1: 3, 2: 5, 3: 13, 4: 15, 7: 17, 8: 17}
CACHE_PATH = '/System/Library/Caches/com.apple.dyld/dyld_shared_cache_armv7'
CACHE_MAPPING = struct.Struct('<3Q2I')
BACKBOARD_CHECK_IN = b'com.apple.backboard.checkin'
SYSTEM_APP_IS_WAITING = 6003000
SYSTEM_APP_CAN_START = 6003001
BACKBOARD_SET_ACCELEROMETER = 6000026
BACKBOARD_BRIGHTNESS_GET = 6000027
BACKBOARD_BRIGHTNESS_TRANSACTION = 6000028
BACKBOARD_BRIGHTNESS_SET = 6000030
BACKBOARD_DISPLAY_START = 6001000
BACKBOARD_MAIN_SCREEN = 6001003
HOST_INFO = 200
HOST_GET_IO_MASTER = 205
HOST_GET_CLOCK_SERVICE = 206
TASK_THREADS = 3402
MACH_PORTS_LOOKUP = 3404
TASK_GET_SPECIAL_PORT = 3409
TASK_GET_EXCEPTION_PORTS = 3414
MACH_PORT_REQUEST_NOTIFICATION = 3213
MACH_NOTIFY_PORT_DELETED = 65
MACH_NOTIFY_SEND_POSSIBLE = 66
MACH_NOTIFY_PORT_DESTROYED = 69
MACH_NOTIFY_NO_SENDERS = 70
MACH_NOTIFY_DEAD_NAME = 72
SEMAPHORE_CREATE = 3418
SEMAPHORE_DESTROY = 3419
MEMORY_SIZE = 512 * 1024 * 1024
MAX_IO = 1024 * 1024
# One message may carry whole bitmaps: a layer tree commit sends a full-screen backing store
# (640 × 960 × 4 bytes) as out-of-line data, and a window whose first commit is refused never
# reaches the render server at all.
MAX_OUT_OF_LINE = 64 * 1024 * 1024
UNMASKABLE_SIGNALS = (1 << (9 - 1)) | (1 << (17 - 1))
DARWIN_SIG_IGN = 1
PRIO_DARWIN_THREAD = 3
PRIO_DARWIN_PROCESS = 4
PRIO_DARWIN_BG = 0x1000
O_CLOEXEC = 0x01000000
GUARD_CLOSE = 1 << 0
GUARD_DUP = 1 << 1
GUARD_ALL = 0xf


class RandomDevice(io.RawIOBase):
    def read(self, size):
        return os.urandom(size)


class ConsoleDevice(io.RawIOBase):
    def __init__(self, stream=None):
        super().__init__()
        self.stream = stream

    def read(self, size):
        return b''

    def write(self, data):
        if self.stream is not None:
            self.stream.write(data)
            self.stream.flush()
        return len(data)


class WorkQueue:
    def __init__(self, entry, pthread_size):
        self.entry = entry
        self.pthread_size = pthread_size
        self.pending = [deque() for _ in range(4)]
        self.idle = []
        self.workers = 0

    def add(self, item, priority, *, flags=0, count=1):
        self.pending[priority].extend((item, flags) for _ in range(count))

    def take(self):
        if not self.idle and self.workers == MAX_WORKERS:
            return None
        return next((queue.popleft() for queue in self.pending if queue), None)


@dataclass
class GuestThread:
    tid: int
    port: int
    stack_base: int = 0
    context: object = None
    entry: int = 0
    semaphore: int = 0
    semaphore_deadline: float | None = None
    semaphore_mach_timeout: bool = False
    mutex: int = 0
    returned: bool = False
    signal_mask: int = 0
    signals_disabled: bool = False
    suspended_signal_mask: int | None = None
    background: bool = False
    startup: tuple | None = None
    terminated: bool = False
    event_wait: EventWait | None = None
    selection: 'DescriptorWait | None' = None
    socket_wait: SocketWait | None = None
    flock: int = 0
    condition: int = 0
    condition_deadline: float | None = None
    mach_receive: 'MachReceive | None' = None
    switch_deadline: float | None = None
    yielded: bool = False
    name: bytes = b''
    # Whether the thread may go to the second core at its next turn; see guest_second_core.
    second_core_ready: bool = False


@dataclass
class Semaphore:
    count: int
    waiters: deque = field(default_factory=deque)


@dataclass
class MutexWait:
    waiters: list = field(default_factory=list)
    prepost: int | None = None


@dataclass
class RWLockWait:
    waiters: list = field(default_factory=list)
    release_waiting_for: tuple | None = None
    reader_generation: int | None = None
    last_unlock: int | None = None


@dataclass
class ConditionWait:
    waiters: list = field(default_factory=list)
    preposted: set = field(default_factory=set)


@dataclass
class FileLock:
    holders: dict = field(default_factory=dict)
    waiters: deque = field(default_factory=deque)

    def allows(self, fd, mode):
        return all(owner == fd or (mode == 1 and held == 1) for owner, held in self.holders.items())


@dataclass
class MachPort:
    context: int = 0
    sequence: int = 0
    queue_limit: int = 5  # MACH_PORT_QLIMIT_DEFAULT
    make_send_count: int = 0
    messages: deque = field(default_factory=deque)


@dataclass
class MachReceive:
    port: int
    address: int
    capacity: int
    options: int
    deadline: float | None


@dataclass
class DescriptorWait:
    sets: tuple
    length: int
    deadline: float | None


@dataclass
class PollWait(DescriptorWait):
    """poll(): the same readiness as select, reported per entry of the guest's pollfd array."""
    address: int = 0
    entries: tuple = ()


class Emulator:
    def __init__(self, *, root=None, trace=False, stop_at_entry=False, stop_on_receive=None,
                 frame_path=None, stop_on_frame=False, stop_on_notify=None, input_fd=None,
                 configured=False, on_notification=None, launch_job=None, installed_apps=(),
                 workspace_frame_directory=None,
                 app_home=None, pid=42, timeout=5, network=False, trust_anchors=(), guest_environment=(),
                 host_gles1=False, initial_event=None, host_openal=False, host_audioqueue=False, battery=Battery(),
                 data_volume=None, wallpaper_directory=None, experimental_configd=False, gate=None):
        self.cpu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        self.cpu.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A9)
        self.cpu.reg_write(UC_ARM_REG_C1_C0_2, 0x00F00000)  # enable VFP/NEON
        self.cpu.reg_write(UC_ARM_REG_FPEXC, 0x40000000)
        self.cpu.reg_write(UC_ARM_REG_CPSR, 0x10)  # user mode, ARM state
        self.filesystem = GuestFiles(root, data_volume=data_volume)
        self.wallpaper_directory = (Path(wallpaper_directory).expanduser().resolve()
                                    if wallpaper_directory is not None else None)
        self.installed_apps = installed_apps
        self.app_home = app_home
        self.guest_environment = tuple(guest_environment)
        if app_home is not None:
            self.filesystem.cwd = app_home
        self.shared_memory = SharedMemory()
        self.memory_entries = {}
        self.memory_entry_bytes = 0
        self.remap_backings = []
        self.shared_vm_ranges = []
        self.file_views = []
        self.root = self.filesystem.root
        self.files = {0: ConsoleDevice(), 1: ConsoleDevice(sys.stdout.buffer), 2: ConsoleDevice(sys.stderr.buffer)}
        self.file_status = {0: 0, 1: 1, 2: 1}
        self.close_on_exec = set()
        self.guarded_fds = {}
        self.creation_mask = 0o022
        self.file_locks = {}
        self.fd_locks = {}
        self.cache_base = None
        self.cache_backing = None
        self.receive_rights = {}
        self.port_sets = {}
        self.port_memberships = {}
        self.message_sequence = 0
        self.mach_timers = {}
        self.vm_max_protection = {}
        self.purgeable_memory = {}
        self.bootstrap_services = {}
        self.launch_jobs = {}
        self.guest_processes = {pid: None}
        self.launch_job = launch_job
        self.workspace_frame_directory = workspace_frame_directory
        # A threading.Event of the host; while it is clear the guest stands still, like a suspended app.
        self.gate = gate
        self.second_core = None
        # Called on the guest's host thread between two scheduler steps, when every thread's
        # registers are saved; the Home screen session saves the guest from here.
        self.between_steps = None
        self.io_registry = {}
        self.io_devices = {}
        self.io_services = {}
        self.io_iterators = {}
        self.io_connections = {}
        self.power = GuestPower(battery)
        self.notifications = GuestNotify(self.handle_notification if stop_on_notify else None)
        self.device_info = None
        self.firmware = None
        self.configured = configured
        self.network = network
        self.experimental_configd = experimental_configd
        self.host_gles1 = host_gles1
        self.host_openal = host_openal
        self.host_audioqueue = host_audioqueue
        self.audio_queue = None
        self.wifi = None
        self.configd = None
        self.sc_helper = None
        self.trust_anchors = trust_anchors
        self.security_port = None
        self.backboard_check_in_port = None
        self.backboard_display_port = None
        self.backboard_hid_port = None
        self.workspace = None
        self.trust_service = None
        self.installation = None
        self.install_port = None
        self.web_bookmarks = None
        self.photo_privacy = None
        self.photos_bridge = None
        self.checkpoint_signal_wait = False
        self.status_bar = None
        self.host_input = (GuestInput(input_fd, self.app_exited if launch_job else None,
                                      app_ready=self.app_ready if launch_job else None,
                                      wallpaper_changed=self.wallpaper_changed if wallpaper_directory else None,
                                      initial_event=initial_event)
                           if input_fd is not None or initial_event is not None else None)
        self.display = None
        self.surfaces = None
        self.default_surface = None
        kernel_ports = (TASK_PORT, HOST_PORT, THREAD_PORT, BOOTSTRAP_PORT, IO_MASTER_PORT, NOTIFY_PORT)
        self.send_rights = Counter({port: 1 for port in kernel_ports})
        self.dead_names = Counter()
        self.send_once = {}
        self.port_notifications = {}
        self.transferred_receivers = {}
        self.semaphores = {}
        self.signal_actions = {}
        self.mutexes = {}
        self.rwlocks = {}
        self.conditions = {}
        self.next_port = 0x203
        self.thread_registration = None
        self.workqueue = None
        self.thread = GuestThread(1, THREAD_PORT)
        self.threads = {self.thread.port: self.thread}
        self.next_tid = 2
        self.ready = deque()
        self.event_waiters = []
        self.selection_waiters = []
        self.socket_waiters = []
        self.mach_waiters = []
        self.sleeping = []
        self.timed_semaphores = []
        self.next_mapping = MAPPING_START
        self.cpu.hook_add(UC_HOOK_INTR, self.profiled_interrupt if guest_profile.ENABLED else self.interrupt)
        self.cpu.hook_add(UC_HOOK_MEM_INVALID, self.invalid_memory)
        self.images = []
        self.process_name = b''
        self.process_path = b''
        self.process_dirty = 0
        self.pid = pid
        self.exit_status = None
        self.trace = trace
        self.stop_at_entry = stop_at_entry
        self.stop_on_receive = stop_on_receive
        self.frame = DisplayFrame(frame_path) if frame_path else None
        self.uikit_window_presents_frames = False
        self.displayed_surface = None
        self.bundle_identifier = None
        self.idle_sequence = None
        self.touch_down_queued = False
        self.touch_down_taken = None
        self.uikit_frame_pending = False
        self.stop_on_frame = stop_on_frame
        self.stop_on_notify = stop_on_notify
        self.on_notification = on_notification
        self.timeout = timeout
        self.reached_receive = False
        self.reached_entry = False
        self.reached_frame = False
        self.reached_notification = False
        self.trap_pc = None

    def log(self, message):
        if self.trace:
            print(f'[guest] {message}', file=sys.stderr, flush=True)

    def unsupported(self, what, error):
        """A request the kernel layer does not handle fails with `error` instead of stopping the app,
        as a real kernel fails what it does not support. Reported once per kind of request."""
        reported = self.__dict__.setdefault('reported_unsupported', set())
        if what not in reported:
            reported.add(what)
            name = os.fsdecode(getattr(self, 'process_name', b'') or b'guest')
            print(f'[kernel] {name}: unsupported {what} at {self.location(self.trap_pc)}; it fails', file=sys.stderr, flush=True)
        return error

    def handle_notification(self, name):
        if self.on_notification is not None:
            self.on_notification(name)
        if name == self.stop_on_notify:
            self.reached_notification = True
            self.log(f'reached notification {os.fsdecode(name)}')
            self.cpu.emu_stop()

    def location(self, address):
        for image in self.images:
            if any(s.address <= address < s.address + s.size for s in image.segments):
                return f'{image.path.name}:0x{address:08x}'
        return f'0x{address:08x}'

    def invalid_memory(self, cpu, access, address, size, value, data):
        self.log(f'memory fault at {self.location(cpu.reg_read(UC_ARM_REG_PC))}, address=0x{address:08x}, size={size}')
        return False

    def map_image(self, image):
        for segment in image.segments:
            start = segment.address
            if start % PAGE or segment.size > 128 * 1024 * 1024:
                raise ValueError(f'{image.path}: unsupported segment layout for {segment.name}')
            size = (segment.size + PAGE - 1) & -PAGE
            self.cpu.mem_map(start, size, UC_PROT_ALL)
            if segment.file_size:
                end = segment.file_offset + segment.file_size
                self.cpu.mem_write(start, bytes(image.data[segment.file_offset:end]))
            self.cpu.mem_protect(start, size, segment.protection & UC_PROT_ALL)
        self.images.append(image)
        self.log(f'mapped {image.path.name} @ 0x{image.header_address:08x}')

    def guest_path(self, name, *, follow_final=True):
        if self.wallpaper_directory is not None:
            base = self.filesystem.base_path(name, follow_final=follow_final)
            wallpaper_root = self.root / 'private/var/mobile/Library/SpringBoard'
            if base.parent == wallpaper_root and base.name in {
                    'LockBackground.cpbitmap', 'HomeBackground.cpbitmap',
                    'LockBackgroundThumbnail.jpg', 'HomeBackgroundThumbnail.jpg'}:
                candidate = self.wallpaper_directory / base.relative_to(self.root)
                if (candidate.is_file() and candidate.resolve().is_relative_to(self.wallpaper_directory)):
                    return candidate
        return self.filesystem.path(name, follow_final=follow_final)

    def wallpaper_changed(self):
        self.notifications.publish(WALLPAPER_NOTIFICATION, self.post_mach_notification, self.log)
        self.log('host delivered SpringBoard wallpaper change notification')

    def cstring(self, address):
        name = bytearray()
        while len(name) < 1024:
            length = min(1024 - len(name), PAGE - address % PAGE)
            part, terminator, _ = self.cpu.mem_read(address, length).partition(b'\0')
            name.extend(part)
            if terminator:
                return os.fsdecode(bytes(name))
            address += length
        raise OSError(errno.ENAMETOOLONG, 'unterminated guest path')

    def shared_region(self, address):
        if not self.root:
            return errno.ENOENT, True
        if self.cache_base is None:
            path = self.guest_path(CACHE_PATH)
            with path.open('rb') as cache:
                header = cache.read(32)
                if len(header) != 32 or header[:16] != b'dyld_v1   armv7\0':
                    raise ValueError('expected a dyld_v1 armv7 shared cache')
                offset, count = struct.unpack_from('<2I', header, 16)
                file_size = path.stat().st_size
                if not 32 <= offset < PAGE or not 1 <= count <= 16:
                    raise ValueError('invalid dyld shared cache mapping table')
                cache.seek(offset)
                mappings = list(CACHE_MAPPING.iter_unpack(cache.read(count * CACHE_MAPPING.size)))
                if len(mappings) != count or mappings[0][2] != 0:
                    raise ValueError('invalid dyld shared cache mappings')
                for start, size, file_offset, _, protection in mappings:
                    if not size or start % PAGE or size % PAGE or file_offset % PAGE or start + size > 2**32:
                        raise ValueError('invalid dyld shared cache mapping address')
                    if file_offset + size > file_size:
                        raise ValueError('truncated dyld shared cache mapping')
                # One private mapping of the file backs every region. Pages the guest never
                # writes stay clean and file-backed, so they are shared between guests and
                # do not count against this process.
                self.cache_backing = mmap.mmap(cache.fileno(), file_size, access=mmap.ACCESS_COPY)
                base = ctypes.addressof(ctypes.c_char.from_buffer(self.cache_backing))
                for start, size, file_offset, _, protection in mappings:
                    self.cpu.mem_map_ptr(start, size, protection & UC_PROT_ALL, base + file_offset)
            self.cache_base = mappings[0][0]
        self.cpu.mem_write(address, struct.pack('<Q', self.cache_base))
        self.log(f'BSD shared_region_check_np() -> 0x{self.cache_base:08x}')
        return 0, False

    def write_stat64(self, address, info, *, file_size=None):
        # armv7 Darwin aligns the 64-bit fields of this 108-byte struct to 4.
        data = bytearray(STAT64_SIZE)
        user, group = self.filesystem.owner(info)
        struct.pack_into('<IHHQIII', data, 0, info.st_dev & 0xffffffff, info.st_mode, info.st_nlink,
                         info.st_ino, user, group, info.st_rdev & 0xffffffff)
        times = (info.st_atime_ns, info.st_mtime_ns, info.st_ctime_ns, int(info.st_birthtime * 1_000_000_000))
        for offset, timestamp in zip(range(28, 60, 8), times):
            seconds, nanoseconds = divmod(timestamp, 1_000_000_000)
            struct.pack_into('<2I', data, offset, seconds & 0xffffffff, nanoseconds)
        struct.pack_into('<qqIII', data, 60, info.st_size if file_size is None else file_size, info.st_blocks,
                         info.st_blksize, info.st_flags, info.st_gen)
        self.cpu.mem_write(address, bytes(data))

    def write_descriptor_stat64(self, file, address):
        if isinstance(file, EventQueue):
            data = bytearray(STAT64_SIZE)
            struct.pack_into('<H', data, 4, stat.S_IFIFO)
            struct.pack_into('<q', data, 60, file.pending_count())
            struct.pack_into('<I', data, 76, (file.layout or KEVENT32).size)
            self.cpu.mem_write(address, bytes(data))
        elif isinstance(file, ConsoleDevice):
            self.write_stat64(address, os.stat(os.devnull))
        elif isinstance(file, SharedDescriptor):
            info = os.fstat(file.backing.file.fileno())
            self.write_stat64(address, info, file_size=file.backing.length)
        else:
            info = file.path.stat() if isinstance(file, GuestDirectory) else os.fstat(file.fileno())
            self.write_stat64(address, info)

    def stack(self, words, argv):
        self.cpu.mem_map(STACK_TOP - STACK_SIZE, STACK_SIZE, UC_PROT_READ | UC_PROT_WRITE)
        cursor = STACK_TOP

        def write_strings(values):
            nonlocal cursor
            pointers = []
            for text in values:
                value = os.fsencode(text) + b'\0'
                cursor -= len(value)
                self.cpu.mem_write(cursor, value)
                pointers.append(cursor)
            return pointers

        environment = {}
        if self.app_home is not None:
            environment.update(HOME=self.app_home, CFFIXED_USER_HOME=self.app_home,
                               TMPDIR=f'{self.app_home}/tmp/', USER='mobile', LOGNAME='mobile')
        environment.update(self.guest_environment)
        args = write_strings(argv)
        env = write_strings(f'{key}={value}' for key, value in environment.items())
        # The legacy apple vector contains the executable path.
        words = words + [len(args), *args, 0, *env, 0, args[0], 0]
        data = struct.pack(f'<{len(words)}I', *words)
        sp = (cursor - len(data)) & -16
        self.cpu.mem_write(sp, data)
        self.cpu.reg_write(UC_ARM_REG_SP, sp)

    def run(self, main, dyld, argv, limit, *, seed_board_capabilities=False):
        with closing(self.run_steps(main, dyld, argv, limit, seed_board_capabilities=seed_board_capabilities,
                                    cooperative=False)) as guest:
            return self.drive(guest)

    def drive(self, guest):
        with guest_profile.start(lambda: os.fsdecode(getattr(self, 'process_name', b'guest'))) as profile:
            while True:
                if self.between_steps is not None:
                    self.between_steps(self)
                if profile is not None:
                    profile.tick()
                try:
                    ran = next(guest)
                except StopIteration as result:
                    return result.value
                if not ran:
                    with guest_profile.section('idle'):
                        woke = self.wait_for_guest_wake()
                    if not woke:
                        self.report_no_runnable_threads()

    def resume(self):
        """Goes on running a guest that guest_hibernate has restored. Returns its exit status."""
        with closing(self.resume_steps()) as guest:
            return self.drive(guest)

    def resume_steps(self):
        try:
            yield from self.execute_steps(None, self.run_limit, False)
        except UcError as exc:
            pc = self.cpu.reg_read(UC_ARM_REG_PC)
            raise ValueError(f'{self.location(pc)}: {exc}') from exc
        finally:
            self.release_run()
        return self.exit_status or 0

    def release_run(self):
        """Closes what a run holds on the host."""
        if self.photos_bridge is not None:
            self.photos_bridge.close(self)
        if self.audio_queue is not None:
            self.audio_queue.close()
        if self.trust_service is not None:
            self.trust_service.close()
        for file in set(self.files.values()):
            file.close()
        for view in tuple(self.file_views):
            for start, end in view.ranges:
                self.cpu.mem_unmap(start, end - start)
            self.close_file_view(view)
        self.shared_memory.close()
        for backing in self.remap_backings:
            for start, end in backing.mappings:
                self.cpu.mem_unmap(start, end - start)
            backing.close()
        for entry in self.memory_entries.values():
            entry.close()
        self.filesystem.close()

    def run_steps(self, main, dyld, argv, limit, *, seed_board_capabilities=False, cooperative=True):
        self.process_name = main.path.name.encode()[:15]
        self.process_path = os.fsencode(argv[0]) + b'\0'
        self.load_bootstrap_services(argv[0])
        self.load_device_info()
        self.photo_privacy = None
        services = set()
        if self.firmware == IOS6:
            service = guest_privacy_service(self.process_path, main.data)
            if service is not None:
                services.add(service)
            try:
                firmware_file = main.path.resolve() == self.guest_path(os.fsdecode(self.process_path[:-1])).resolve()
            except OSError:
                firmware_file = False
            if firmware_file:
                if self.process_path in ADDRESS_BOOK_APPLICATIONS:
                    services.add(ADDRESS_BOOK_SERVICE)
                services |= entitled_services(self.process_path, main.data)
        if services:
            database_writer = False
            if (self.process_path == ASSETSD_PROCESS
                    or (self.process_path in (PHOTOS_PROCESS, SETTINGS_PHOTOS_PROCESS, CAMERA_PROCESS)
                        and self.photos_bridge is not None
                        and self.filesystem.shared_volume)):
                try:
                    program = os.fsdecode(self.process_path[:-1])
                    database_writer = main.path.resolve() == self.guest_path(program).resolve()
                except OSError:
                    pass
            self.photo_privacy = GuestPhotoPrivacy(self.allocate_port(), services=services, database_writer=database_writer)
            self.bootstrap_services[TCC_SERVICE] = self.photo_privacy.port
        for application in self.installed_apps:
            if self.installation is None:
                raise ValueError('importing apps requires supported iOS firmware')
            self.installation.install(application)
        if (self.firmware == IOS6 and (seed_board_capabilities or self.process_name == b'SpringBoard')
                and CAPABILITIES not in self.shared_memory.objects):
            capabilities = ios6_board_capabilities(self.guest_path(BOARD_PROFILE), self.display,
                                                   self.installation.all_applications())
            self.shared_memory.seed(CAPABILITIES, capabilities)
        if self.configured:
            self.configure_guest()
            if (self.firmware == IOS6 and self.process_name == b'SpringBoard'
                    and self.frame is not None and not self.stop_at_entry):
                self.seed_launch_services_store(dyld, limit)
        self.configure_springboard_battery(main.path)
        self.map_image(main)
        start_image = main
        stack_prefix = []
        if dyld:
            # Legacy commpage: a zero time snapshot asks libc to use its syscall.
            commpage = COMMPAGE_IOS6 if (self.device_info or {}).get('BuildVersion') == '10A403' else COMMPAGE
            self.cpu.mem_map(commpage, PAGE, UC_PROT_READ)
            if commpage == COMMPAGE_IOS6:
                # ARM OSAtomic uses bit 15 for uniprocessor and bits 16–23 for CPU count.
                self.cpu.mem_write(commpage + 0x20, struct.pack('<I', (1 << 16) | (1 << 15)))
                # libdispatch reads active, physical, and logical CPU counts separately.
                self.cpu.mem_write(commpage + 0x34, b'\x01\x01\x01')
            self.map_image(dyld)
            start_image = dyld
            stack_prefix.append(main.header_address)
        if main.entry is not None and (dyld or self.stop_at_entry):
            address = main.entry & ~1
            self.cpu.hook_add(UC_HOOK_CODE, self.main_entry, begin=address, end=address)
        elif self.stop_at_entry:
            raise ValueError(f'{main.path}: no main executable entry to observe')
        entry = start_image.entry
        if entry is None:
            raise ValueError(f'{start_image.path}: no ARM LC_UNIXTHREAD entry')
        self.stack(stack_prefix, argv)
        self.log(f'entry {self.location(entry & ~1)}, sp=0x{self.cpu.reg_read(UC_ARM_REG_SP):08x}')
        gles = audio = None
        try:
            if self.photos_bridge is not None:
                if self.process_path == ASSETSD_PROCESS:
                    self.photos_bridge.attach_assetsd(self, main)
                else:
                    self.photos_bridge.attach_photos(self, main)
            if self.network and self.device_info is not None:
                self.load_trust_service()
            start_renderer = (self.firmware == IOS6 and dyld and main.entry and not self.stop_at_entry
                              and (self.frame is not None
                                   or self.stop_on_notify == b'com.apple.springboard.bootedcleanly'))
            if start_renderer:
                prepare_ios6_renderer(self, self.guest_path(CACHE_PATH), main.entry)
                if self.frame is not None:
                    install_uikit_window_capture(self, main.path)
            host_adapters = [option for enabled, option in (
                (self.host_gles1, '--host-gles'), (self.host_openal, '--host-openal'),
                (self.host_audioqueue, '--host-audioqueue'),
            ) if enabled]
            if host_adapters:
                if self.firmware != IOS6 or not dyld:
                    raise ValueError(f'{", ".join(host_adapters)} requires a dynamic iPhone3,1 iOS 6.0 guest')
                if not start_renderer:
                    verify_ios6_cache(self.guest_path(CACHE_PATH), ', '.join(host_adapters))
                if self.host_gles1:
                    gles = GuestGLES(self)
                if self.host_openal:
                    audio = GuestOpenAL(self)
                if self.host_audioqueue:
                    self.audio_queue = GuestAudioQueue(self)
            yield from self.execute_steps(entry, limit, cooperative)
        except UcError as exc:
            pc = self.cpu.reg_read(UC_ARM_REG_PC)
            raise ValueError(f'{self.location(pc)}: {exc}') from exc
        finally:
            if audio is not None:
                audio.close()
            if gles is not None:
                gles.close()
            self.release_run()
        if self.reached_checkpoint():
            return 0
        if self.stop_on_receive:
            raise ValueError(f'{main.path}: guest stopped before receiving the requested Mach message')
        if self.stop_on_frame:
            raise ValueError(f'{main.path}: guest stopped before submitting a painted frame')
        if self.stop_on_notify:
            raise ValueError(f'{main.path}: guest stopped before posting {os.fsdecode(self.stop_on_notify)}')
        if self.exit_status is None:
            pc = self.cpu.reg_read(UC_ARM_REG_PC)
            raise ValueError(f'{self.location(pc)}: guest stopped before exit (instruction or time limit)')
        if self.stop_at_entry:
            raise ValueError(f'{main.path}: guest exited before reaching the executable entry')
        return self.exit_status

    def reached_checkpoint(self):
        return (self.reached_receive or self.reached_frame or self.reached_notification
                or (self.stop_at_entry and self.reached_entry))

    def execute_steps(self, entry, limit, cooperative):
        self.second_core = second_core_for(self.cpu)
        try:
            yield from self.schedule_threads(entry, limit, cooperative)
        finally:
            if self.second_core is not None:
                self.recall_second_core()
                self.second_core.close()
                self.second_core = None

    def pause_until_wake(self, seconds):
        """Sleeps for `seconds`, or less when the thread on the second core comes back first."""
        runner = self.second_core
        with guest_profile.section('idle'):
            if runner is not None and runner.thread is not None:
                runner.wait(seconds)
            else:
                time.sleep(seconds)

    def recall_second_core(self, thread=None):
        """Brings the thread on the second core back among the ready ones; with `thread`, only if it is that one."""
        runner = self.second_core
        if runner is None or runner.thread is None or (thread is not None and runner.thread is not thread):
            return
        returned = runner.take(wait=True)
        returned.second_core_ready = False
        self.ready.appendleft(returned)

    def schedule_threads(self, entry, limit, cooperative):
        self.deadline = guest_clock.monotonic() + self.timeout
        if entry is None:
            # A restored guest: its threads are where they were when it was saved.
            initial = self.initial_context
        else:
            initial = self.initial_context = self.cpu.context_save()
            self.run_limit = limit
            self.thread.context = initial
            self.thread.entry = entry
            self.ready.append(self.thread)
        second = self.second_core
        while True:
            if self.gate is not None and not self.gate.is_set():
                self.recall_second_core()
                self.gate.wait()
            if second is not None and second.thread is not None:
                returned = second.take()
                if returned is not None:
                    # It needs the kernel layer: first in line, so that its call is served at once.
                    returned.second_core_ready = False
                    self.ready.appendleft(returned)
            if self.wifi is not None:
                self.wifi.pump()
            if self.configd is not None:
                self.configd.pump()
            if self.photos_bridge is not None:
                self.photos_bridge.pump(self)
            self.deliver_host_events()
            if self.status_bar is not None:
                self.refresh_status_bar()
            if self.display is not None and self.display.vsync:
                self.display.refresh(guest_clock.monotonic_ns(), self.post_display_tick)
            self.deliver_trust_replies()
            if self.audio_queue is not None:
                self.audio_queue.deliver()
            self.expire_mach_timers()
            self.wake_event_waiters()
            self.wake_descriptor_waiters()
            self.wake_socket_waiters()
            self.expire_conditions()
            self.wake_mach_waiters()
            self.wake_sleeping_threads()
            self.expire_semaphore_waits()
            if self.reached_receive:
                return
            timeout = int((self.deadline - guest_clock.monotonic()) * 1_000_000)
            if timeout <= 0:
                return
            queue = self.workqueue
            item = queue.take() if queue is not None else None
            if item is not None:
                thread = self.prepare_worker(queue, item, initial)
            elif self.ready:
                thread = self.ready.popleft()
                if thread.startup is not None:
                    self.cpu.context_restore(initial)
                    self.load_thread_start(*thread.startup)
                    thread.startup = None
                elif second is not None and thread.second_core_ready and second.thread is None:
                    second.give(thread)
                    continue
                else:
                    self.cpu.context_restore(thread.context)
            else:
                yield False
                continue

            self.thread = thread
            thread.yielded = False
            pending_wake = (cooperative or self.event_waiters or self.selection_waiters or self.socket_waiters
                            or self.host_input or self.thread_deadlines()
                            or (self.trust_service is not None and self.trust_service.pending)
                            or (self.audio_queue is not None and self.audio_queue.active))
            quantum = min(limit, THREAD_QUANTUM) if self.ready or pending_wake else limit
            if self.ready and thread.background:
                # Leave background work runnable, with a smaller share of the guest CPU.
                quantum = min(quantum, THREAD_QUANTUM // 2)
            on_second = second is not None and second.suits(thread)
            if on_second:
                quantum = min(quantum, FIRST_CORE_QUANTUM)
            elif second is not None and second.thread is not None:
                # The thread on the second core may need the kernel layer at any moment.
                quantum = min(quantum, THREAD_QUANTUM)
            profile = guest_profile.current()
            if profile is None:
                self.cpu.emu_start(thread.entry, 0, timeout=timeout, count=quantum)
            else:
                before = self.cpu.instructions_executed
                bucket = 'render' if thread.name == RENDER_SERVER_THREAD else 'guest'
                with guest_profile.section(bucket):
                    self.cpu.emu_start(thread.entry, 0, timeout=timeout, count=quantum)
                profile.count(f'{bucket}_k', (self.cpu.instructions_executed - before) / 1000)
            if self.exit_status is not None or self.reached_checkpoint():
                return
            thread.context = self.cpu.context_save()
            thread.entry = self.cpu.reg_read(UC_ARM_REG_PC) | bool(self.cpu.reg_read(UC_ARM_REG_CPSR) & 0x20)
            if thread.terminated:
                yield True
                continue
            if thread.returned:
                queue.idle.append(thread)
            elif not (thread.semaphore or thread.mutex or thread.event_wait or thread.selection or thread.flock or thread.condition
                      or thread.socket_wait or thread.mach_receive or thread.switch_deadline
                      or thread.suspended_signal_mask is not None):
                thread.second_core_ready = on_second
                self.ready.append(thread)

            queue = self.workqueue
            if len(self.ready) == 1 and self.ready[0] is thread and not pending_wake and quantum == limit and not thread.yielded:
                if queue is None or not any(queue.pending):
                    return
            yield True

    def report_no_runnable_threads(self):
        semaphores = ', '.join(f'0x{port:x}' for port, sem in self.semaphores.items() if sem.waiters)
        mutexes = ', '.join(f'0x{addr:x}' for addr, mutex in self.mutexes.items() if mutex.waiters)
        rwlocks = ', '.join(f'0x{addr:x}' for addr, lock in self.rwlocks.items() if lock.waiters)
        conditions = ', '.join(f'0x{addr:x}' for addr, cv in self.conditions.items() if cv.waiters)
        ports = ', '.join(f'0x{waiter.mach_receive.port:x}' for waiter in self.mach_waiters)
        raise ValueError(f'no runnable guest threads; semaphores [{semaphores}], '
                         f'mutexes [{mutexes}], rwlocks [{rwlocks}], conditions [{conditions}], Mach ports [{ports}]')

    def wake_event_waiters(self):
        now = guest_clock.monotonic()
        for thread in tuple(self.event_waiters):
            try:
                value = thread.event_wait.poll(self.cpu, now, thread)
                if value is None:
                    continue
                error = False
            except OSError as exc:
                value, error = exc.errno, True
            except UcError:
                value, error = errno.EFAULT, True
            self.write_bsd_result(thread.context, value, error)
            thread.event_wait = None
            self.event_waiters.remove(thread)
            self.ready.append(thread)
            self.log(f'kevent resumed guest thread {thread.tid} -> {value}')

    def wait_for_guest_wake(self):
        deadlines = [self.deadline]
        backends = set()
        read_filter, write_filter = select.KQ_FILTER_READ, select.KQ_FILTER_WRITE
        if self.trust_service is not None and self.trust_service.pending:
            backends.add((self.trust_service.fileno(), read_filter))
        if self.audio_queue is not None and self.audio_queue.active:
            backends.add((self.audio_queue.fileno(), read_filter))
        if self.host_input is not None and not self.host_input.pending and self.host_input.descriptor is not None:
            backends.add((self.host_input.descriptor, read_filter))
        elif self.host_input is not None and self.host_input.pending:
            deadlines.append(guest_clock.monotonic() + 0.02)  # an event is being held back; look again soon
        for thread in self.event_waiters:
            wait = thread.event_wait
            if wait.deadline is not None:
                deadlines.append(wait.deadline)
            backends.update((fd, read_filter) for fd in wait.queue.backend_descriptors())
        for thread in self.selection_waiters:
            wait = thread.selection
            if wait.deadline is not None:
                deadlines.append(wait.deadline)
            for direction, (_, descriptors) in enumerate(wait.sets):
                for fd in descriptors:
                    file = self.files.get(fd)
                    if direction == 0 and isinstance(file, EventQueue):
                        backends.update((backend, read_filter) for backend in file.backend_descriptors())
                    elif isinstance(file, NetworkSocket):
                        if direction < 2:
                            backends.add((file.fileno(), (read_filter, write_filter)[direction]))
                        else:
                            # Legacy iOS select exposes TCP urgent data on exceptfds.
                            deadlines.append(guest_clock.monotonic() + 0.01)
        for thread in self.socket_waiters:
            wait = thread.socket_wait
            if wait.deadline is not None:
                deadlines.append(wait.deadline)
            backends.add((wait.target.fileno(), (read_filter, write_filter)[wait.direction]))
        deadlines.extend(self.thread_deadlines())
        if self.second_core is not None and self.second_core.thread is not None:
            backends.add((self.second_core.wake_read, read_filter))
        if not backends and len(deadlines) == 1:
            return False
        timeout = max(0, min(deadlines) - guest_clock.monotonic())
        if backends:
            with closing(select.kqueue()) as poller:
                changes = [select.kevent(fd, filt, select.KQ_EV_ADD) for fd, filt in backends]
                poller.control(changes, len(backends), timeout)
        else:
            time.sleep(timeout)
        return True

    def deliver_host_events(self):
        if self.host_input is None:
            return
        ios6 = self.firmware is IOS6
        self.host_input.poll(ios6=ios6)
        service = SYSTEM_APP_EVENT_SERVICE if ios6 else SYSTEM_EVENT_SERVICE
        name = self.bootstrap_services.get(service)
        port = self.receive_rights.get(name)
        if port is None:
            return
        pending = self.host_input.pending
        while pending and len(port.messages) < port.queue_limit:
            body = pending[0]
            kind, = struct.unpack_from('<I', body)
            touch = kind == 3001 and len(body) >= EVENT_RECORD.size + 38
            if touch and self.touch_down_queued and struct.unpack_from('<I', body, EVENT_RECORD.size)[0] != 1:
                # A quick tap can reach a busy guest as one batch, and the keyboard ignores a touch
                # that began and ended in the same pass of the run loop. Whatever follows a touch's
                # beginning waits until the guest has taken that, and a moment longer.
                now = guest_clock.monotonic()
                if port.messages:
                    self.touch_down_taken = None
                    break
                if self.touch_down_taken is None:
                    self.touch_down_taken = now
                if now < self.touch_down_taken + TOUCH_SEPARATION:
                    break
                self.touch_down_queued = False
            pending.popleft()
            header = MSG_HEADER.pack(17 << 8, MSG_HEADER.size + len(body), 0, name, 0, GRAPHICS_EVENT_MESSAGE)
            self.enqueue_mach_message(port, header + body)
            if touch:
                x, y = struct.unpack_from('<ff', body, 16)
                phase, = struct.unpack_from('<I', body, EVENT_RECORD.size)
                if phase == 1:
                    self.touch_down_queued, self.touch_down_taken = True, None
                identity = body[EVENT_RECORD.size + 37]
                self.log(f'input GraphicsServices touch phase={phase} id={identity} x={x:g} y={y:g} -> 0x{name:x}')
            else:
                self.log(f'input GraphicsServices event {kind} -> 0x{name:x}')

    def thread_deadlines(self):
        deadlines = [thread.condition_deadline for condition in self.conditions.values()
                     for _, thread in condition.waiters if thread.condition_deadline is not None]
        deadlines.extend(waiter.mach_receive.deadline for waiter in self.mach_waiters
                         if waiter.mach_receive.deadline is not None)
        deadlines.extend(ticks / 1_000_000_000 for ticks in self.mach_timers.values() if ticks is not None)
        deadlines.extend(thread.switch_deadline for thread in self.sleeping)
        deadlines.extend(thread.semaphore_deadline for thread in self.timed_semaphores)
        if self.wifi is not None:
            deadlines.extend(deadline for _, deadline in self.wifi.pending_scans.values())
            deadlines.extend(deadline for _, deadline in self.wifi.pending_joins.values())
            deadlines.extend(deadline for _, deadline in self.wifi.pending_links.values())
        if self.display is not None:
            deadlines.extend(self.display.refresh_deadlines())
        if self.status_bar is not None and self.status_bar.deadline is not None:
            deadlines.append(self.status_bar.deadline)
        return deadlines

    def wake_sleeping_threads(self):
        now = guest_clock.monotonic()
        for thread in tuple(self.sleeping):
            if thread.switch_deadline <= now:
                thread.switch_deadline = None
                self.sleeping.remove(thread)
                self.ready.append(thread)

    def expire_semaphore_waits(self):
        now = guest_clock.monotonic()
        for thread in tuple(self.timed_semaphores):
            if thread.semaphore_deadline <= now:
                self.semaphores[thread.semaphore].waiters.remove(thread)
                mach_timeout = thread.semaphore_mach_timeout
                self.resume_semaphore(thread)
                if mach_timeout:
                    thread.context.reg_write(UC_ARM_REG_R0, KERN_OPERATION_TIMED_OUT)
                else:
                    self.write_bsd_result(thread.context, errno.ETIMEDOUT, True)

    def expire_conditions(self):
        now = guest_clock.monotonic()
        for addr, condition in tuple(self.conditions.items()):
            for waiter in tuple(condition.waiters):
                _, thread = waiter
                if thread.condition_deadline is None or thread.condition_deadline > now:
                    continue
                condition.waiters.remove(waiter)
                suffix = 0x100 if not condition.waiters and not condition.preposted else 0
                self.resume_condition(thread, errno.ETIMEDOUT | suffix, True)
            if not condition.waiters and not condition.preposted:
                del self.conditions[addr]

    def prepare_worker(self, queue, job, initial):
        item, flags = job
        reused = bool(queue.idle)
        if reused:
            thread = queue.idle.pop()
            self.cpu.context_restore(thread.context)
        else:
            self.cpu.context_restore(initial)
            stack = self.reserve_thread_stack(WORKER_STACK_SIZE, queue.pthread_size)
            thread = self.new_thread()
            thread.stack_base = stack
            queue.workers += 1

        pthread = thread.stack_base + WORKER_STACK_SIZE
        worker_flags = (flags | (0x20000 if reused else 0)) if flags else int(reused)
        registers = (pthread, thread.port, thread.stack_base, item, worker_flags, 0)
        self.load_thread_start(pthread, registers, reset_tls=not reused)
        thread.entry = queue.entry
        thread.returned = False
        self.log(f'work queue dispatch entry=0x{queue.entry:08x}, item=0x{item:08x}, thread={thread.tid}')
        return thread

    def new_thread(self):
        port = self.allocate_port()
        self.send_rights[port] = 1
        thread = GuestThread(self.next_tid, port)
        self.next_tid += 1
        self.threads[port] = thread
        return thread

    def reserve_thread_stack(self, size, pthread_size):
        guard = self.map_anonymous(PAGE + size + pthread_size, UC_PROT_READ | UC_PROT_WRITE)
        self.cpu.mem_protect(guard, PAGE, 0)
        return guard + PAGE

    def load_thread_start(self, stack, registers, *, reset_tls=True):
        if reset_tls:
            self.cpu.cpr_write(15, 0, 13, 0, 3, 0, False, 0)
        for register, value in zip(REG_ARGS, registers):
            self.cpu.reg_write(register, value)
        self.cpu.reg_write(UC_ARM_REG_SP, (stack - 16) & -16)
        self.cpu.reg_write(UC_ARM_REG_LR, 0)

    def create_thread(self, function, argument, stack, pthread, flags):
        if self.thread_registration is None or not self.thread_registration[0] or not function:
            return errno.EINVAL, True
        trampoline, _, pthread_size = self.thread_registration[:3]
        if flags & PTHREAD_START_CUSTOM:
            if stack < 32 or not pthread:
                return errno.EINVAL, True
            stack_top = stack
        else:
            if stack < PAGE:
                return errno.EINVAL, True
            stack_top = self.reserve_thread_stack(stack, pthread_size) + stack
            pthread = stack_top
        thread = self.new_thread()
        thread.entry = trampoline
        thread.startup = (stack_top, (pthread, thread.port, function, argument, stack, flags))
        self.ready.append(thread)
        self.log(f'BSD bsdthread_create(function=0x{function:x}) -> thread {thread.tid}')
        self.cpu.emu_stop()
        return pthread, False

    def terminate_thread(self, address, size, port, semaphore):
        if size and address:
            if address % PAGE or address + size > 2**32:
                return errno.EINVAL, True
            mapped_size = (size + PAGE - 1) & -PAGE
            if self.vm_regions(address, mapped_size) is None:
                return errno.EINVAL, True
            try:
                self.deallocate_memory(address, mapped_size)
            except UcError:
                return errno.EINVAL, True
        if semaphore:
            self.semaphore_trap(-33, semaphore)
        if port and self.send_rights[port]:
            self.send_rights[port] -= 1
        self.log(f'BSD bsdthread_terminate(thread={self.thread.tid})')
        del self.threads[self.thread.port]
        self.thread.terminated = True
        self.cpu.emu_stop()
        return 0, False

    def main_entry(self, cpu, address, size, data):
        self.reached_entry = True
        self.log(f'reached executable entry {self.location(address)}')
        if self.stop_at_entry:
            if not self.trace:
                print(f'reached executable entry {self.location(address)}')
            cpu.emu_stop()

    def profiled_interrupt(self, cpu, number, data):
        with guest_profile.section('kernel'):
            return self.interrupt(cpu, number, data)

    def interrupt(self, cpu, number, _):
        pc = cpu.reg_read(UC_ARM_REG_PC)
        thumb = bool(cpu.reg_read(UC_ARM_REG_CPSR) & 0x20)
        expected = bytes.fromhex('80df' if thumb else '800000ef')
        self.trap_pc = pc - len(expected)
        if number != 2 or cpu.mem_read(self.trap_pc, len(expected)) != expected:
            raise ValueError(f'{self.location(self.trap_pc)}: unsupported ARM exception {number}')
        raw = cpu.reg_read(UC_ARM_REG_R12)
        syscall = raw if raw < 2**31 else raw - 2**32
        args = [cpu.reg_read(reg) for reg in REG_ARGS]
        if raw == 0x80000000:
            if args[3] == 0:  # sys_icache_invalidate, used by the original JavaScriptCore JIT.
                address, length = args[:2]
                if length and address + length <= 2**32:
                    cpu.ctl_remove_cache(address, address + length)
                self.log(f'ARM icache_invalidate(0x{address:08x}, size=0x{length:x})')
            elif args[3] == 1:  # sys_dcache_flush
                # All guest threads and virtual display surfaces see the same coherent memory.
                self.log(f'ARM dcache_flush(0x{args[0]:08x}, size=0x{args[1]:x})')
            elif args[3] == 2:
                self.cpu.cpr_write(15, 0, 13, 0, 3, 0, False, args[0])
                self.log(f'ARM set_cthread_self(0x{args[0]:08x})')
            else:
                self.unsupported(f'ARM platform call {args[3]}', 0)
            result = 0
        elif syscall < 0:
            result = self.mach(syscall, args)
        else:
            if syscall == 0:  # syscall(number, ...), used by the old dyld
                syscall, args = args[0], args[1:]
            try:
                result, error = self.bsd(syscall, args)
            except io.UnsupportedOperation:
                result, error = errno.EBADF, True
            except OSError as exc:
                result, error = exc.errno, True
            except UcError:
                result, error = errno.EFAULT, True
            self.write_bsd_result(cpu, result, error)
            return
        cpu.reg_write(UC_ARM_REG_R0, result)

    @staticmethod
    def write_bsd_result(registers, result, error):
        status = registers.reg_read(UC_ARM_REG_CPSR) & ~(1 << 29)
        registers.reg_write(UC_ARM_REG_CPSR, status | (int(error) << 29))
        registers.reg_write(UC_ARM_REG_R0, result)

    def bsd(self, syscall, args):
        match syscall:
            case 1:
                self.exit_status = args[0] & 0xFF
                self.log(f'BSD exit({self.exit_status})')
                self.cpu.emu_stop()
                return 0, False
            case 328 if args[1] == 6:  # __pthread_kill(thread, SIGABRT): abort() after an uncaught exception
                self.exit_status = 128 + 6
                self.log('BSD __pthread_kill(SIGABRT): the guest aborted')
                self.cpu.emu_stop()
                return 0, False
            case 3 | 396:
                fd, address, count = args[:3]
                file = self.files.get(fd)
                if file is None or isinstance(file, EventQueue) or self.file_status[fd] & 3 == 1:
                    return errno.EBADF, True
                if isinstance(file, NetworkSocket):
                    return self.socket_transfer(fd, address, count, 0, 0, 0, receive=True)
                data = file.read(min(count, MAX_IO))
                self.cpu.mem_write(address, bytes(data))
                self.log(f'BSD read(fd={fd}, len={count}) -> {len(data)}')
                return len(data), False
            case 4 | 121 | 397 | 412:  # write / writev / write_nocancel / writev_nocancel
                fd, address, count = args[:3]
                file = self.files.get(fd)
                if file is None or not self.file_status[fd] & 3 or isinstance(file, (EventQueue, GuestDirectory)):
                    return errno.EBADF, True
                try:
                    if syscall in (121, 412):
                        if not 1 <= count <= 1024:
                            return errno.EINVAL, True
                        vectors = tuple(struct.iter_unpack('<2I', self.cpu.mem_read(address, count * 8)))
                        length = sum(size for _, size in vectors)
                        if length > MAX_IO:
                            return errno.EINVAL, True
                        data = b''.join(bytes(self.cpu.mem_read(pointer, size)) for pointer, size in vectors if size)
                    else:
                        if count > MAX_IO:
                            return errno.EINVAL, True
                        data = bytes(self.cpu.mem_read(address, count)) if count else b''
                except UcError:
                    return errno.EFAULT, True
                self.log(f'BSD write(fd={fd}, len={len(data)})')
                if isinstance(file, NetworkSocket):
                    return self.socket_io(fd, file, 1, lambda: file.backend.send(data))
                return file.write(data), False
            case 5 | 398 | 441:  # open / open_nocancel / guarded_open_np
                guard = None
                if syscall == 441:
                    path, guard_pointer, guard_flags, flags, creation_mode = args[:5]
                    if not flags & O_CLOEXEC or not guard_flags & GUARD_DUP or guard_flags & ~GUARD_ALL:
                        return errno.EINVAL, True
                    guard, = struct.unpack('<Q', self.cpu.mem_read(guard_pointer, 8))
                    if not guard:
                        return errno.EINVAL, True
                else:
                    path, flags, creation_mode = args[:3]
                name = self.cstring(path)
                self.log(f'BSD open({name!r}, 0x{flags:x})')
                directory = bool(flags & 0x00100000)  # O_DIRECTORY
                # O_{CLOEXEC,DIRECTORY,EXCL,TRUNC,CREAT,NOFOLLOW,SYNC,EXLOCK,SHLOCK,APPEND,NONBLOCK,ACCMODE}
                # The photo library marks an image being written with a file it holds locked.
                supported = 0x01300000 | 0x0fbf  # and O_SYMLINK, which only matters for a link
                if flags & ~supported or flags & 3 == 3:
                    return errno.ENOTSUP, True
                if flags & 0x100 and self.guest_path(name, follow_final=False).is_symlink():
                    return errno.ELOOP, True  # SQLite opens its temporary files with O_NOFOLLOW
                fd = self.free_fd()
                if fd is None:
                    return errno.EMFILE, True
                if not directory and name == '/dev/null':
                    if flags & 0x800:
                        return errno.EEXIST, True
                    self.files[fd] = ConsoleDevice()
                elif flags & 0xe0b:
                    if directory:
                        return errno.EINVAL, True
                    if flags & 0x400:
                        path = self.guest_path(name)
                        try:
                            self.check_file_resize(path.stat(), 0)
                        except FileNotFoundError:
                            pass
                    self.files[fd] = self.filesystem.open_writable(name, flags, creation_mode & ~self.creation_mask)
                elif not directory and name in ('/dev/random', '/dev/urandom'):
                    self.files[fd] = RandomDevice()
                else:
                    path = self.guest_path(name)
                    mode = path.stat().st_mode
                    if stat.S_ISDIR(mode):
                        self.files[fd] = GuestDirectory(self.filesystem, name, path)
                    elif directory:
                        return errno.ENOTDIR, True
                    elif stat.S_ISREG(mode):
                        self.files[fd] = self.filesystem.open_readable(name, path)
                    else:
                        return errno.ENOENT, True
                self.file_status[fd] = flags & 0xf
                if flags & O_CLOEXEC:
                    self.close_on_exec.add(fd)
                if guard is not None:
                    self.guarded_fds[fd] = guard, guard_flags
                    self.log(f'BSD guarded_open_np(fd={fd}, guard flags=0x{guard_flags:x})')
                return fd, False
            case 6 | 399 | 442:  # close / close_nocancel / guarded_close_np
                fd = args[0]
                if syscall == 442:
                    guard, = struct.unpack('<Q', self.cpu.mem_read(args[1], 8))
                if fd not in self.files:
                    return errno.EBADF, True
                if syscall == 442:
                    record = self.guarded_fds.get(fd)
                    if record is None:
                        return errno.EINVAL, True
                    if guard != record[0]:
                        return errno.EPERM, True
                    self.log(f'BSD guarded_close_np(fd={fd})')
                elif self.guarded_fd_flags(fd) & GUARD_CLOSE:
                    return errno.EPERM, True
                self.close_fd(fd)
                return 0, False
            case 10:  # unlink
                name = self.cstring(args[0])
                self.log(f'BSD unlink({name!r})')
                self.filesystem.unlink(name)
                return 0, False
            case 12:  # chdir
                name = self.cstring(args[0])
                self.filesystem.chdir(name)
                self.log(f'BSD chdir({name!r})')
                return 0, False
            case 15:  # chmod
                name = self.cstring(args[0])
                self.filesystem.chmod(name, args[1])
                return 0, False
            case 16:  # chown
                name = self.cstring(args[0])
                self.filesystem.chown(name, *args[1:3])
                self.log(f'BSD chown({name!r})')
                return 0, False
            case 20:
                self.log(f'BSD getpid() -> {self.pid}')
                return self.pid, False
            case 24 | 25 | 43 | 47:
                return 501, False
            case 27 | 28 | 401 | 402:  # recvmsg / sendmsg, including the nocancel forms
                return self.socket_vectors(*args[:3], receive=syscall in (27, 401))
            case 29 | 403:  # recvfrom
                return self.socket_transfer(*args[:6], receive=True)
            case 30 | 404:  # accept
                return self.socket_accept(*args[:3])
            case 31 | 32:  # getpeername / getsockname
                fd, address, length = args[:3]
                file = self.network_descriptor(fd)
                peer = file.backend.getpeername() if syscall == 31 else file.backend.getsockname()
                self.write_socket_address(address, length, peer)
                return 0, False
            case 33:  # access
                name, mode = self.cstring(args[0]), args[1]
                self.log(f'BSD access({name!r}, 0x{mode:x})')
                self.filesystem.access(name, mode)
                return 0, False
            case 37:  # kill
                return self.send_guest_signal(*args[:2])
            case 41:  # dup
                return self.duplicate_fd(args[0], 0)
            case 46:  # sigaction
                signal, new, old = args[:3]
                if not 1 <= signal < DARWIN_NSIG or UNMASKABLE_SIGNALS & (1 << (signal - 1)):
                    return errno.EINVAL, True
                if old:
                    handler, _, mask, flags = self.signal_actions.get(signal, (0, 0, 0, 2))
                    self.cpu.mem_write(old, struct.pack('<3I', handler, mask, flags))
                if new:
                    handler, trampoline, mask, flags = struct.unpack('<4I', self.cpu.mem_read(new, 16))
                    self.signal_actions[signal] = (handler, trampoline, mask & ~UNMASKABLE_SIGNALS, flags)
                self.log(f'BSD sigaction({signal})')
                return 0, False
            case 48 | 329:
                how, new, old = args[:3]
                if old:
                    self.cpu.mem_write(old, struct.pack('<I', self.thread.signal_mask))
                if new:
                    mask, = struct.unpack('<I', self.cpu.mem_read(new, 4))
                    if how == 1:  # SIG_BLOCK
                        self.thread.signal_mask |= mask
                    elif how == 2:  # SIG_UNBLOCK
                        self.thread.signal_mask &= ~mask
                    elif how == 3:  # SIG_SETMASK
                        self.thread.signal_mask = mask
                    else:
                        return errno.EINVAL, True
                    self.thread.signal_mask &= ~UNMASKABLE_SIGNALS
                self.log('BSD sigprocmask()')
                return 0, False
            case 58:  # readlink
                name, output, capacity = self.cstring(args[0]), args[1], args[2]
                if not capacity:
                    return errno.EINVAL, True
                path = self.guest_path(name, follow_final=False)
                target = os.fsencode(os.readlink(path))[:capacity]
                self.cpu.mem_write(output, target)
                self.log(f'BSD readlink({name!r})')
                return len(target), False
            case 54:  # ioctl
                fd, request = args[:2]
                if fd not in self.files:
                    return errno.EBADF, True
                file = self.files[fd]
                if isinstance(file, NetworkSocket):
                    if request == 0xc020698e and self.wifi is not None:  # SIOCGIFEFLAGS, armv7
                        interface = bytes(self.cpu.mem_read(args[2], 16))
                        if interface.split(b'\0', 1)[0] != b'en0':
                            return errno.ENXIO, True
                        self.cpu.mem_write(args[2], interface + bytes(16))
                        return 0, False
                    if request == 0xc0286938 and self.wifi is not None:  # SIOCGIFMEDIA, armv7
                        interface = bytes(self.cpu.mem_read(args[2], 16))
                        if interface.split(b'\0', 1)[0] != b'en0':
                            return errno.ENXIO, True
                        media = 0x80  # IFM_IEEE80211 | IFM_AUTO
                        status = 1 | (2 if self.wifi.powered and self.wifi.joined else 0)
                        self.cpu.mem_write(args[2], interface + struct.pack('<6I',
                                           media, 0, status, media, 0, 0))
                        return 0, False
                    if request == 0x8004667e:  # FIONBIO
                        mode, = struct.unpack('<I', self.cpu.mem_read(args[2], 4))
                        flags = self.file_status[fd] & ~NONBLOCK
                        return self.fcntl(fd, 4, flags | (NONBLOCK if mode else 0))
                    if request == 0x4004667f:  # FIONREAD
                        self.cpu.mem_write(args[2], fcntl.ioctl(file.fileno(), request, bytes(4)))
                        return 0, False
                self.log(f'BSD ioctl(fd={fd}, request=0x{request:08x}) -> ENOTTY')
                return errno.ENOTTY, True
            case 60:  # umask
                previous = self.creation_mask
                self.creation_mask = args[0] & 0o7777
                self.log(f'BSD umask(0o{self.creation_mask:o}) -> 0o{previous:o}')
                return previous, False
            case 65 | 405:  # msync / msync_nocancel
                address, length, flags = args[:3]
                if address % PAGE or not length or address + length > 2**32 or flags not in (0, 1, 0x10):
                    return errno.EINVAL, True
                if self.vm_regions(address, length) is None:
                    return errno.ENOMEM, True
                end = address + length
                for view in self.file_views:
                    if any(address < high and low < end for low, high in view.ranges):
                        view.flush()
                self.log(f'BSD msync(0x{address:x}, 0x{length:x}, flags=0x{flags:x})')
                return 0, False
            case 73:
                start, length = args[:2]
                if not length or start % PAGE or start + length > 2**32:
                    return errno.EINVAL, True
                self.deallocate_memory(start, length)
                return 0, False
            case 74:
                start, length, protection = args[:3]
                if protection & ~UC_PROT_ALL or start % PAGE or start + length > 2**32:
                    return errno.EINVAL, True
                status = self.vm_protect(start, length, False, protection)
                return (0, False) if not status else ({1: errno.ENOMEM, 2: errno.EACCES, 4: errno.EINVAL}[status], True)
            case 75:
                self.log(f'BSD madvise(advice={args[2]})')
                return (0, False) if args[2] in (1, 5) else (errno.EINVAL, True)
            case 90:  # dup2
                original, target = args[:2]
                if original not in self.files or target >= FD_LIMIT:
                    return errno.EBADF, True
                if self.guarded_fd_flags(original) & GUARD_DUP:
                    return errno.EPERM, True
                if original != target:
                    if target in self.files:
                        if self.guarded_fd_flags(target) & GUARD_CLOSE:
                            return errno.EPERM, True
                        self.close_fd(target)
                    self.files[target] = self.files[original]
                    self.file_status[target] = self.file_status[original]
                return target, False
            case 92 | 406:
                return self.fcntl(*args[:3])
            case 93 | 407:  # select / select_nocancel
                return self.select_descriptors(*args[:5])
            case 95 | 408 | 187:  # fsync / fsync_nocancel / fdatasync
                fd = args[0]
                file = self.files.get(fd)
                if file is None or isinstance(file, (EventQueue, LocalSocket, NetworkSocket, RandomDevice, SharedDescriptor)):
                    return errno.EBADF, True
                if isinstance(file, GuestDirectory):
                    directory = os.open(file.path, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(directory)
                    finally:
                        os.close(directory)
                elif self.file_status[fd] & 3:
                    os.fsync(file.fileno())
                return 0, False
            case 96:  # setpriority
                which, who, priority = args[:3]
                if which != PRIO_DARWIN_THREAD:
                    return errno.ENOTSUP, True
                if who:
                    return errno.EINVAL, True
                self.thread.background = priority == PRIO_DARWIN_BG
                self.log(f'BSD setpriority(thread={self.thread.tid}, background={int(self.thread.background)})')
                return 0, False
            case 97:  # socket
                family, kind, protocol = args[:3]
                fd = self.free_fd()
                if fd is None:
                    return errno.EMFILE, True
                if family == 1:  # AF_LOCAL
                    if kind not in (1, 2) or protocol:
                        return errno.EPROTONOSUPPORT, True
                    file = LocalSocket(kind)
                elif self.network and family in (AF_INET, AF_INET6):
                    if not self.network_online:
                        return errno.ENETDOWN, True
                    file = NetworkSocket(family, kind, protocol)
                else:
                    return errno.EAFNOSUPPORT, True
                self.files[fd] = file
                self.file_status[fd] = 2  # O_RDWR
                self.log(f'BSD socket({family}, {kind}) -> {fd}')
                return fd, False
            case 98 | 409:  # connect / connect_nocancel
                return self.socket_connect(*args[:3])
            case 100:  # getpriority
                which, who = args[:2]
                if which == PRIO_DARWIN_THREAD:
                    return (errno.EINVAL, True) if who else (int(self.thread.background), False)
                if which != PRIO_DARWIN_PROCESS:
                    return errno.ENOTSUP, True
                if who not in (0, self.pid) and self.guest_processes.get(who, -1) is not None:
                    return errno.ESRCH, True
                return 0, False  # All live guest processes are initially foreground.
            case 104:  # bind
                fd, address, length = args[:3]
                file = self.network_descriptor(fd)
                file.bind(self.read_socket_address(address, length, file.family))
                return 0, False
            case 106:  # listen
                fd, backlog = args[:2]
                self.network_descriptor(fd).listen(backlog)
                return 0, False
            case 105 | 118:
                return self.socket_option(*args[:5], read=syscall == 118)
            case 116:
                seconds, nanoseconds = divmod(time.time_ns(), 1_000_000_000)
                timeval, timezone = args[:2]
                if timeval:
                    # The 9A334 ARM wrapper stores the two return registers into timeval.
                    self.cpu.reg_write(UC_ARM_REG_R1, nanoseconds // 1000)
                if timezone:
                    self.cpu.mem_write(timezone, bytes(8))
                self.log('BSD gettimeofday()')
                return (seconds if timeval else 0), False
            case 117:  # getrusage
                who, usage = args[:2]
                if who not in (0, 0xffffffff):  # RUSAGE_SELF, RUSAGE_CHILDREN
                    return errno.EINVAL, True
                # The 32-bit struct rusage: user and system time as timevals, then 14 counters. A
                # guest's own user time is that of the host thread running it; nothing runs below an app.
                seconds, microseconds = divmod(int(time.thread_time() * 1_000_000), 1_000_000) if who == 0 else (0, 0)
                try:
                    self.cpu.mem_write(usage, struct.pack('<2I', seconds, microseconds) + bytes(64))
                except UcError:
                    return errno.EFAULT, True
                self.log(f'BSD getrusage({"self" if who == 0 else "children"})')
                return 0, False
            case 2 | 59 | 66 | 244:  # fork, execve, vfork, posix_spawn: a sandboxed app may not start processes
                return errno.EPERM, True
            case 7 | 173 | 400 | 416:  # wait4, waitid and their nocancel forms: an app has no children
                return errno.ECHILD, True
            case 36:  # sync: every write already reached the host
                return 0, False
            case 39:  # getppid: apps are children of launchd
                return 1, False
            case 81:  # getpgrp
                return self.pid, False
            case 151:  # getpgid
                return (self.pid, False) if args[0] in (0, self.pid) else (errno.ESRCH, True)
            case 82:  # setpgid
                return 0, False
            case 147:  # setsid: an app already leads its own session
                return errno.EPERM, True
            case 52:  # sigpending: no signal waits behind a blocked mask
                if args[0]:
                    self.cpu.mem_write(args[0], bytes(4))
                return 0, False
            case 53:  # sigaltstack: signals run on the thread's own stack
                if args[1]:
                    self.cpu.mem_write(args[1], struct.pack('<3I', 0, 0, 4))  # SS_DISABLE
                return 0, False
            case 83 | 86:  # setitimer / getitimer: no interval timer is ever armed
                which, old = (args[0], args[2]) if syscall == 83 else (args[0], args[1])
                if which > 2:
                    return errno.EINVAL, True
                if old:
                    self.cpu.mem_write(old, bytes(16))
                if syscall == 83 and args[1] and any(self.cpu.mem_read(args[1], 16)):
                    self.unsupported('interval timer signals (setitimer)', 0)
                return 0, False
            case 89:  # getdtablesize
                return FD_LIMIT, False
            case 195 | 203 | 204:  # setrlimit, mlock, munlock
                return 0, False
            case 23 | 181 | 182 | 183:  # setuid, setgid, setegid, seteuid: only to mobile itself
                return (0, False) if args[0] == 501 else (errno.EPERM, True)
            case 126 | 127:  # setreuid / setregid
                return (0, False) if all(value in (501, 0xffffffff) for value in args[:2]) else (errno.EPERM, True)
            case 79:  # getgroups: mobile is in its own group only
                size, groups = args[:2]
                if size:
                    self.cpu.mem_write(groups, struct.pack('<I', 501))
                return 1, False
            case 34 | 191:  # chflags, pathconf
                name = self.cstring(args[0])
                self.filesystem.access(name, 0)
                return (0, False) if syscall == 34 else self.path_limit(args[1])
            case 35 | 123 | 139 | 192:  # fchflags, fchown, futimes, fpathconf
                if args[0] not in self.files:
                    return errno.EBADF, True
                return self.path_limit(args[1]) if syscall == 192 else (0, False)
            case 230 | 417:  # poll / poll_nocancel
                return self.poll_entries(*args[:3])
            case 120 | 411:  # readv
                fd, address, count = args[:3]
                file = self.network_descriptor(fd)
                buffers, size = self.socket_buffers(address, count)
                if not size:
                    return 0, False

                def read_vectors():
                    data = file.backend.recv(size)
                    self.write_vectors(buffers, data)
                    return len(data)

                return self.socket_io(fd, file, 0, read_vectors)
            case 124:  # fchmod
                fd, mode = args[:2]
                file = self.files.get(fd)
                if file is None:
                    return errno.EBADF, True
                if not isinstance(file, io.FileIO) or not file.writable():
                    return errno.EROFS, True
                # Writable regular descriptors refer to the guest's copy-on-write volume.
                os.fchmod(file.fileno(), mode & 0o777)
                self.log(f'BSD fchmod(fd={fd}, mode=0o{mode & 0o777:o})')
                return 0, False
            case 9:  # link
                source, target = (self.cstring(arg) for arg in args[:2])
                self.log(f'BSD link({source!r}, {target!r})')
                self.filesystem.link(source, target)
                return 0, False
            case 128:  # rename
                source, target = (self.cstring(arg) for arg in args[:2])
                self.log(f'BSD rename({source!r}, {target!r})')
                self.filesystem.rename(source, target)
                return 0, False
            case 131:  # flock
                return self.flock(*args[:2])
            case 133 | 413:  # sendto
                return self.socket_transfer(*args[:6], receive=False)
            case 134:  # shutdown
                file = self.files.get(args[0])
                if file is None:
                    return errno.EBADF, True
                if isinstance(file, NetworkSocket):
                    file.backend.shutdown(args[1])
                    return 0, False
                if not isinstance(file, LocalSocket):
                    return errno.ENOTSOCK, True
                file.shutdown(args[1])
                return 0, False
            case 135:  # socketpair
                return self.socket_pair(*args[:4])
            case 136:  # mkdir
                name = self.cstring(args[0])
                self.log(f'BSD mkdir({name!r})')
                self.filesystem.mkdir(name, args[1] & ~self.creation_mask)
                return 0, False
            case 137:  # rmdir
                name = self.cstring(args[0])
                self.log(f'BSD rmdir({name!r})')
                self.filesystem.rmdir(name)
                return 0, False
            case 138:  # utimes
                name, timeval = self.cstring(args[0]), args[1]
                times = None
                if timeval:
                    atime, ausec, mtime, musec = struct.unpack('<4i', self.cpu.mem_read(timeval, 16))
                    if not 0 <= ausec < 1_000_000 or not 0 <= musec < 1_000_000:
                        return errno.EINVAL, True
                    times = atime * 1_000_000_000 + ausec * 1000, mtime * 1_000_000_000 + musec * 1000
                self.filesystem.utimes(name, times)
                self.log(f'BSD utimes({name!r})')
                return 0, False
            case 142:  # gethostuuid
                address, timeout = args[:2]
                self.cpu.mem_read(timeout, 8)  # XNU copies in the ARM32 timespec before returning the UUID.
                self.cpu.mem_write(address, VIRTUAL_PLATFORM_UUID)
                self.log('BSD gethostuuid()')
                return 0, False
            case 153 | 154 | 414 | 415:  # pread and pwrite, including the nocancel forms
                return self.positioned_io(*args[:5], write=syscall in (154, 415))
            case 180:  # kdebug_trace
                self.log(f'BSD kdebug_trace(0x{args[0]:08x})')
                return 0, False  # The guest kernel trace buffer is disabled.
            case 194:
                resource, address = args[:2]
                limits = {3: (STACK_SIZE, STACK_SIZE), 8: (FD_LIMIT, FD_LIMIT)}
                values = limits.get(resource & ~0x1000)
                if values is None:
                    return errno.EINVAL, True
                self.cpu.mem_write(address, struct.pack('<2Q', *values))
                self.log(f'BSD getrlimit(resource={resource & ~0x1000})')
                return 0, False
            case 196 | 344:  # getdirentries / getdirentries64
                fd, buffer, capacity, offset = args[:4]
                file = self.files.get(fd)
                if file is None:
                    return errno.EBADF, True
                if not isinstance(file, GuestDirectory):
                    return errno.ENOTDIR, True
                wide = syscall == 344
                data, position = file.read_entries(min(capacity, MAX_IO), wide)
                self.cpu.mem_write(buffer, bytes(data))
                self.cpu.mem_write(offset, struct.pack('<Q' if wide else '<I', position))
                self.log(f'BSD getdirentries(fd={fd}) -> {len(data)}')
                return len(data), False
            case 197:
                start, size, protection, flags = args[:4]
                # MAP_JIT is used for anonymous buffers in the emulated CPU's address space.
                anonymous = flags in (0x1001, 0x1002, 0x1012, 0x1802)
                if not size or protection & ~UC_PROT_ALL or not (anonymous or flags in (1, 2, 0x12)):
                    return self.unsupported(f'mmap flags 0x{flags:x}', errno.EINVAL), True
                fixed = bool(flags & 0x10)  # MAP_FIXED
                if fixed:
                    end = (start + size + PAGE - 1) & -PAGE
                    if start % PAGE or start < MAPPING_START or end > MAPPING_END:
                        return errno.EINVAL, True
                    if self.vm_regions(start, end - start) is None:
                        return errno.ENOMEM, True
                # Without MAP_FIXED the address is only a wish; the mapping goes wherever there is room.
                if not anonymous:
                    if len(args) != 7:
                        return errno.EINVAL, True
                    handle, low, high = args[4:]
                    offset = low | high << 32
                    if offset >= 2**63 or offset % PAGE:
                        return errno.EINVAL, True
                    file = self.files.get(handle)
                    if file is None:
                        return errno.EBADF, True
                    if isinstance(file, SharedDescriptor):
                        return self.map_shared_memory(file, flags, offset, size, protection)
                    if isinstance(file, (ConsoleDevice, EventQueue, GuestDirectory, LocalSocket, RandomDevice)):
                        return errno.ENODEV, True
                    if flags == 1 and protection & UC_PROT_WRITE:
                        if self.file_status[handle] & 3 != 2:
                            return errno.EACCES, True
                        address = self.map_file_view(file, offset, size, protection)
                    elif flags == 1 and file in self.filesystem.data_files and not protection & UC_PROT_EXEC:
                        address = self.map_file_view(file, offset, size, protection, readonly=True)
                    else:
                        address = self.map_file(file, offset, size, protection, fixed=start if fixed else None)
                    self.log(f'BSD mmap(fd={handle}, offset=0x{offset:x}, size=0x{size:x}) -> 0x{address:x}')
                    return address, False
                if fixed:
                    self.deallocate_memory(start, size)
                    self.cpu.mem_map(start, end - start, protection)
                    address = start
                else:
                    address = self.map_anonymous(size, protection)
                self.log(f'BSD mmap(size=0x{size:x}) -> 0x{address:x}')
                return address, False
            case 199:  # lseek
                fd, low, high, whence = args[:4]
                file = self.files.get(fd)
                if file is None:
                    return errno.EBADF, True
                if not isinstance(file, (io.FileIO, io.BufferedReader)):
                    return errno.ESPIPE, True
                if whence not in (0, 1, 2):
                    return errno.EINVAL, True
                offset, = struct.unpack('<q', struct.pack('<2I', low, high))
                position = file.seek(offset, whence)
                self.cpu.reg_write(UC_ARM_REG_R1, position >> 32)
                return position & 0xffffffff, False
            case 201:  # ftruncate
                fd, low, high = args[:3]
                length = low | high << 32
                file = self.files.get(fd)
                if file is None:
                    return errno.EBADF, True
                if not self.file_status[fd] & 3:
                    return errno.EINVAL, True
                if length > MEMORY_SIZE:
                    return errno.EFBIG, True
                if isinstance(file, SharedDescriptor):
                    file.backing.truncate(length, (length + PAGE - 1) & -PAGE)
                elif not isinstance(file, (EventQueue, GuestDirectory, RandomDevice, LocalSocket)):
                    self.check_file_resize(os.fstat(file.fileno()), length)
                    os.ftruncate(file.fileno(), length)
                else:
                    return errno.ENOTSUP, True
                self.log(f'BSD ftruncate(fd={fd}, size=0x{length:x})')
                return 0, False
            case 202:
                return self.sysctl(*args[:6])
            case 266:  # shm_open
                name, flags = self.cstring(args[0]), args[1]
                self.log(f'BSD shm_open({name!r}, 0x{flags:x})')
                fd = self.free_fd()
                if fd is None:
                    return errno.EMFILE, True
                self.files[fd] = self.shared_memory.open(name, flags)
                self.file_status[fd] = flags & 3
                self.close_on_exec.add(fd)
                return fd, False
            case 267:  # shm_unlink
                name = self.cstring(args[0])
                self.log(f'BSD shm_unlink({name!r})')
                self.shared_memory.unlink(name)
                return 0, False
            case 220:  # getattrlist
                return self.file_attributes(*args[:5])
            case 234 | 235 | 236 | 237 | 238 | 239 | 240 | 241:  # extended attributes, by path or descriptor
                return self.extended_attribute(syscall, args)
            case 242:  # fsctl
                path, command, _, options = args[:4]
                name = self.cstring(path)
                self.log(f'BSD fsctl({name!r}, command=0x{command:x}, options=0x{options:x})')
                self.guest_path(name).stat()
                return errno.ENOTSUP, True  # The virtual data volume has no HFS control operations.
            case 286:  # gettid returns ESRCH when the thread has no identity override.
                return errno.ESRCH, True
            case 294:
                return self.shared_region(args[0])
            case 301 | 302:
                return self.psynch_mutex(syscall, *args[:6])
            case 303 | 304 | 305 | 312:
                return self.psynch_condition(syscall, args)
            case 306 | 307 | 308:
                return self.psynch_rwlock(syscall, *args[:5])
            case 309:  # psynch_rw_unlock2 is unsupported in this Darwin ABI.
                return errno.ENOTSUP, True
            case 323 if len(args) >= 6 and tuple(args[:4]) == (1, 10, 4, 3):
                # process_policy(PROCESS, SET, RESOURCE_USAGE, RUSAGE_CPU, attributes, pid, 0)
                address, target = args[4:6]
                if self.guest_processes.get(target, -1) is not None:
                    return errno.ESRCH, True
                if target != self.pid:
                    return errno.ENOTSUP, True
                attributes = struct.Struct('<IIQQ')  # action, percentage, interval in seconds, deadline
                regions = self.vm_regions(address, attributes.size)
                if not address or not regions or not all(protection & UC_PROT_READ for _, _, protection in regions):
                    return errno.EFAULT, True
                action, _, _, _ = attributes.unpack(self.cpu.mem_read(address, attributes.size))
                if action > 5:  # PROC_POLICY_RSRCACT_NOTIFY_EXC is the last resource action.
                    return errno.EINVAL, True
                self.log(f'BSD process_policy(pid={target}, CPU resource action={action}) -> ENOTSUP')
                return errno.ENOTSUP, True
            case 327:
                self.log('BSD issetugid() -> 0')
                return 0, False
            case 331:  # __disable_threadsignal
                self.thread.signals_disabled = True
                self.log(f'BSD __disable_threadsignal(thread={self.thread.tid})')
                return 0, False
            case 334 | 423:  # __semwait_signal and __semwait_signal_nocancel
                return self.bsd_semaphore_wait(*args[:7])
            case 336:  # proc_info
                if len(args) != 7:
                    return errno.EINVAL, True
                call, pid, flavor, argument, _, buffer, capacity = args
                if call == 8:  # proc_dirtycontrol
                    return self.proc_dirtycontrol(pid, flavor, argument)
                if (call, flavor) == (5, 2):  # PROC_SELFSET_THREADNAME
                    if pid != self.pid:
                        return errno.EINVAL, True
                    if capacity > 63:
                        return errno.ENAMETOOLONG, True
                    self.thread.name = bytes(self.cpu.mem_read(buffer, capacity)).split(b'\0', 1)[0]
                    self.log(f'BSD proc_info(thread={self.thread.tid}, name={self.thread.name!r})')
                    return 0, False
                if call != 2 or flavor not in (3, 11, 13):
                    return self.unsupported(f'proc_info call {call}, flavor {flavor}', errno.ENOTSUP), True
                if pid != self.pid:
                    return errno.ESRCH, True
                if flavor == 11:  # PROC_PIDPATHINFO
                    if capacity > 4096:
                        return errno.EOVERFLOW, True
                    if capacity < max(1024, len(self.process_path)):
                        return errno.ENOMEM, True
                    self.cpu.mem_write(buffer, self.process_path)
                    return 0, False
                if flavor == 3:  # PROC_PIDTBSDINFO
                    info = struct.pack('<12I16s32s6I2Q', 0, 2, 0, pid, 1, *([501] * 6), 0,
                                       self.process_name, b'', len(self.files), pid, 0, 0xffffffff, 0, 0, 0, 0)
                else:  # PROC_PIDT_SHORTBSDINFO
                    info = struct.pack('<4I16s8I', pid, 1, pid, 2, self.process_name, 0,
                                       501, 501, 501, 501, 501, 501, 0)
                if capacity < len(info):
                    return errno.ENOMEM, True
                self.cpu.mem_write(buffer, info)
                self.log(f'BSD proc_info(pid={pid}, flavor={flavor})')
                return len(info), False
            case 338 | 340:
                name = self.cstring(args[0])
                follow_final = syscall == 338
                self.log(f'BSD {"stat64" if follow_final else "lstat64"}({name!r})')
                path = self.guest_path(name, follow_final=follow_final)
                self.write_stat64(args[1], path.stat() if follow_final else path.lstat())
                return 0, False
            case 339 | 343:  # fstat64 / fstat64_extended
                fd, output = args[:2]
                file = self.files.get(fd)
                if not file or isinstance(file, (LocalSocket, RandomDevice)):
                    return errno.EBADF, True
                extended = syscall == 343
                stat_writable = not extended or self.guest_output_is_writable(output, STAT64_SIZE)
                if stat_writable:
                    self.write_descriptor_stat64(file, output)
                if extended:
                    security, size = args[2:4]
                    if security:
                        if not self.guest_output_is_writable(size, 4):
                            return errno.EFAULT, True
                        # The guest has no extended file security records. XNU still copies out size_t.
                        self.cpu.mem_write(size, bytes(4))
                return (0, False) if stat_writable else (errno.EFAULT, True)
            case 345:  # statfs64
                name = self.cstring(args[0])
                path = self.guest_path(name)
                base = self.filesystem.base_path(name, follow_final=True)
                is_data = base.relative_to(self.root).parts[:2] == ('private', 'var')
                self.write_statfs64(args[1], path, is_data)
                self.log(f'BSD statfs64({name!r})')
                return 0, False
            case 346:  # fstatfs64
                fd, output = args[:2]
                file = self.files.get(fd)
                if isinstance(file, GuestDirectory):
                    path = file.path
                    base = self.filesystem.base_path(file.name, follow_final=True)
                    is_data = base.relative_to(self.root).parts[:2] == ('private', 'var')
                elif isinstance(file, (io.FileIO, io.BufferedReader)):
                    path = file.fileno()
                    is_data = os.fstatvfs(path).f_fsid != os.statvfs(self.root).f_fsid
                else:
                    return errno.EBADF, True
                self.write_statfs64(output, path, is_data)
                return 0, False
            case 347:  # getfsstat64
                output, capacity, flags = args[:3]
                if flags not in (0, 1, 2, 4) or capacity & 0x80000000:
                    return errno.EINVAL, True
                mounts = ((self.root, False), (self.guest_path('/private/var'), True))
                record_size = struct.calcsize('<Ii5Q6I16s1024s1024s32x')
                count = len(mounts) if not output else min(len(mounts), capacity // record_size)
                for index in range(count if output else 0):
                    path, is_data = mounts[index]
                    self.write_statfs64(output + index * record_size, path, is_data)
                self.log(f'BSD getfsstat64(count={count}, flags={flags})')
                return count, False
            case 357:  # getaudit_addr, a default unaudited ARMv7 session
                address, length = args[:2]
                if length < 48:
                    return errno.EINVAL, True
                audit = bytearray(48)
                struct.pack_into('<I', audit, 0, 0xFFFFFFFF)  # AU_DEFAUDITID
                struct.pack_into('<I', audit, 16, 4)  # AU_IPv4
                self.cpu.mem_write(address, bytes(audit))
                return 0, False
            case 360:
                return self.create_thread(*args[:5])
            case 361:
                return self.terminate_thread(*args[:4])
            case 362:  # kqueue
                fd = self.free_fd()
                if fd is None:
                    return errno.EMFILE, True
                self.files[fd] = EventQueue(self.port_sets, self.mach_port_event, self.files.get,
                                            self.guest_processes, mach_receive=self.receive_mach_event)
                self.file_status[fd] = 2
                self.log(f'BSD kqueue() -> {fd}')
                return fd, False
            case 363 | 369:  # kevent / kevent64
                return self.kevent(syscall, args)
            case 366:
                if self.thread_registration is not None or not 0 < args[2] <= 64 * 1024:
                    return errno.EINVAL, True
                self.thread_registration = tuple(args)
                self.log('BSD bsdthread_register()')
                return 0, False
            case 367:
                if self.thread_registration is None:
                    return errno.EINVAL, True
                if self.workqueue is None:
                    _, entry, pthread_size = self.thread_registration[:3]
                    if not entry:
                        return errno.EINVAL, True
                    self.workqueue = WorkQueue(entry, pthread_size)
                self.log('BSD workq_open()')
                return 0, False
            case 368:
                action, item, count, priority = args[:4]
                if action == 0x10:  # WQOPS_QUEUE_NEWSPISUPP, before workq_open
                    self.log('BSD workq_kernreturn(WQOPS_QUEUE_NEWSPISUPP)')
                    return 0, False
                queue = self.workqueue
                if queue is None:
                    return errno.EINVAL, True
                if action == 1:  # WQOPS_QUEUE_ADD
                    priority &= ~0x10000  # WORKQUEUE_OVERCOMMIT
                    if not item or priority >= 4:
                        return errno.EINVAL, True
                    queue.add(item, priority)
                    self.cpu.emu_stop()
                    return 0, False
                if action == 0x20:  # WQOPS_QUEUE_REQTHREADS
                    category = priority & ~0x10000
                    if item or not 1 <= count <= MAX_WORKERS or category >= len(queue.pending):
                        return errno.EINVAL, True
                    queue.add(0, category, flags=priority | 0x40000, count=count)  # WQ_FLAG_THREAD_NEWSPI
                    self.log(f'BSD workq_kernreturn(WQOPS_QUEUE_REQTHREADS, count={count}, priority=0x{priority:x})')
                    self.cpu.emu_stop()
                    return 0, False
                if action == 4 and self.thread.stack_base:  # WQOPS_THREAD_RETURN
                    self.thread.returned = True
                    self.cpu.emu_stop()
                    return 0, False
                return self.unsupported(f'work queue operation {action}', errno.EINVAL), True
            case 372:  # thread_selfid (64-bit result)
                self.cpu.reg_write(UC_ARM_REG_R1, 0)
                return self.thread.tid, False
            case 381:  # __mac_syscall
                policy, operation, request = self.cstring(args[0]), args[1], args[2]
                if (policy == 'Sandbox' and operation == 2 and request
                        and self.photo_privacy is not None and self.photo_privacy.database_writer):
                    try:
                        data = self.cpu.mem_read(request, SANDBOX_CHECK.size)
                        result = photos_database_write_result(data, request, self.pid, self.cstring)
                    except (OSError, UcError):
                        result = None
                    if result is not None:
                        if not self.guest_output_is_writable(result, 8):
                            return errno.EFAULT, True
                        self.cpu.mem_write(result, bytes(8))
                        self.log(f'Sandbox approved the stock {os.fsdecode(self.process_name)} Photos database write check')
                        return 0, False
                self.log(f'BSD __mac_syscall({policy!r}, op={operation}) -> ENOSYS')
                return errno.ENOSYS, True
            case 410 if self.checkpoint_signal_wait:  # checkpointd waits while its Mach worker builds the cache
                self.thread.suspended_signal_mask = args[0] & ~UNMASKABLE_SIGNALS
                self.log(f'BSD sigsuspend(thread={self.thread.tid})')
                self.cpu.emu_stop()
                return errno.EINTR, True
            case 428:  # audit_session_self, no guest audit session
                return 0, False
            case 435:  # pid_hibernate requires the kernel's process freezer.
                self.log('BSD pid_hibernate() -> ENOTSUP')
                return errno.ENOTSUP, True
        return self.unsupported(f'BSD syscall {syscall}', errno.ENOSYS), True

    def free_fd(self):
        return next((number for number in range(FD_LIMIT) if number not in self.files), None)

    def guarded_fd_flags(self, fd):
        return self.guarded_fds.get(fd, (0, 0))[1]

    def close_fd(self, fd):
        file = self.files.pop(fd)
        self.guarded_fds.pop(fd, None)
        if self.filesystem.shared_volume and isinstance(file, (io.FileIO, io.BufferedReader)):
            info = os.fstat(file.fileno())
            self.filesystem.data_volume.record_locks.release(self.filesystem, (info.st_dev, info.st_ino))
        if isinstance(file, NetworkSocket):
            for queue in set(item for item in self.files.values() if isinstance(item, EventQueue)):
                queue.close_descriptor(fd)
            for thread in tuple(self.socket_waiters):
                if thread.socket_wait.fd == fd:
                    self.finish_socket_wait(thread, errno.EBADF, True)
        if not any(other is file for other in self.files.values()):
            file.close()
        self.file_status.pop(fd, None)
        self.close_on_exec.discard(fd)
        self.close_flock(fd)

    def duplicate_fd(self, original, minimum):
        file = self.files.get(original)
        if file is None:
            return errno.EBADF, True
        if self.guarded_fd_flags(original) & GUARD_DUP:
            return errno.EPERM, True
        if not 0 <= minimum < FD_LIMIT:
            return errno.EINVAL, True
        fd = next((number for number in range(minimum, FD_LIMIT) if number not in self.files), None)
        if fd is None:
            return errno.EMFILE, True
        self.files[fd] = file
        self.file_status[fd] = self.file_status[original]
        self.log(f'BSD dup(fd={original}) -> {fd}')
        return fd, False

    def select_descriptors(self, width, readers, writers, exceptional, timeout):
        if width > FD_LIMIT:
            return errno.EINVAL, True
        deadline = None
        if timeout:
            seconds, microseconds = struct.unpack('<2i', self.cpu.mem_read(timeout, 8))
            if seconds < 0 or not 0 <= microseconds < 1_000_000:
                return errno.EINVAL, True
            deadline = guest_clock.monotonic() + seconds + microseconds / 1_000_000
        length = ((width + 31) // 32) * 4
        sets = []
        for pointer in (readers, writers, exceptional):
            mask = int.from_bytes(self.cpu.mem_read(pointer, length), 'little') if pointer and length else 0
            descriptors = tuple(fd for fd in range(width) if mask & (1 << fd))
            sets.append((pointer, descriptors))
        wait = DescriptorWait(tuple(sets), length, deadline)
        value = self.poll_descriptors(wait, guest_clock.monotonic())
        if value is not None:
            return value, False
        self.thread.selection = wait
        self.selection_waiters.append(self.thread)
        self.log(f'BSD select(width={width}) blocked thread {self.thread.tid}')
        self.cpu.emu_stop()
        return 0, False

    @staticmethod
    def path_limit(name):
        """pathconf values of the iOS data volume (case-sensitive HFS+)."""
        limits = {1: 32767, 2: 1024, 3: 1024, 4: 255, 5: 1024, 6: 512, 7: 200112, 8: 200112, 9: 0xff,
                  10: 255, 11: 1, 12: 1, 18: 64}
        return (limits[name], False) if name in limits else (errno.EINVAL, True)

    def poll_entries(self, address, count, milliseconds):
        if count > FD_LIMIT:
            return errno.EINVAL, True
        entries = tuple(struct.iter_unpack('<ihh', self.cpu.mem_read(address, count * 8))) if count else ()
        entries = tuple((fd, events & 0xffff) for fd, events, _ in entries)
        readers = tuple(fd for fd, events in entries if fd >= 0 and events & 0xc3)  # POLLIN, PRI, RDNORM, RDBAND
        writers = tuple(fd for fd, events in entries if fd >= 0 and events & 0x104)  # POLLOUT, WRBAND
        deadline = None if milliseconds == 0xffffffff else guest_clock.monotonic() + milliseconds / 1000
        wait = PollWait(((0, readers), (0, writers), (0, ())), 0, deadline, address, entries)
        value = self.poll_descriptors(wait, guest_clock.monotonic())
        if value is not None:
            return value, False
        self.thread.selection = wait
        self.selection_waiters.append(self.thread)
        self.log(f'BSD poll(count={count}) blocked thread {self.thread.tid}')
        self.cpu.emu_stop()
        return 0, False

    def descriptor_ready(self, file, direction):
        if isinstance(file, NetworkSocket):
            return file.ready(direction)
        if direction == 2:
            return False
        if isinstance(file, EventQueue):
            return direction == 0 and file.pending_count()
        if isinstance(file, LocalSocket):
            return file.service is not None and (direction == 1 or file.read_shutdown or bool(file.service.responses))
        return True

    def poll_descriptors(self, wait, now):
        if isinstance(wait, PollWait):
            results = []
            for fd, events in wait.entries:
                file = self.files.get(fd) if fd >= 0 else None
                if fd < 0:
                    revents = 0
                elif file is None:
                    revents = 0x20  # POLLNVAL
                else:
                    revents = ((events & 0xc3) if self.descriptor_ready(file, 0) else 0) | \
                              ((events & 0x104) if self.descriptor_ready(file, 1) else 0)
                results.append(revents)
            count = sum(1 for revents in results if revents)
            if count or (wait.deadline is not None and now >= wait.deadline):
                for index, revents in enumerate(results):
                    self.cpu.mem_write(wait.address + index * 8 + 6, struct.pack('<H', revents))
                return count
            return None
        masks = []
        for direction, (_, descriptors) in enumerate(wait.sets):
            mask = 0
            for fd in descriptors:
                file = self.files.get(fd)
                if file is None:
                    raise OSError(errno.EBADF, 'invalid descriptor in guest select')
                if isinstance(file, NetworkSocket):
                    ready = file.ready(direction)
                elif direction == 2:
                    continue
                elif isinstance(file, EventQueue):
                    ready = direction == 0 and file.pending_count()
                elif isinstance(file, LocalSocket):
                    ready = file.service is not None and (
                        direction == 1 or file.read_shutdown or bool(file.service.responses)
                    )
                else:
                    ready = True
                if ready:
                    mask |= 1 << fd
            masks.append(mask)
        count = sum(mask.bit_count() for mask in masks)
        if count or (wait.deadline is not None and now >= wait.deadline):
            for (pointer, _), mask in zip(wait.sets, masks):
                if pointer and wait.length:
                    self.cpu.mem_write(pointer, mask.to_bytes(wait.length, 'little'))
            return count
        return None

    def wake_descriptor_waiters(self):
        now = guest_clock.monotonic()
        for thread in tuple(self.selection_waiters):
            try:
                value = self.poll_descriptors(thread.selection, now)
                if value is None:
                    continue
                error = False
            except OSError as exc:
                value, error = exc.errno, True
            except UcError:
                value, error = errno.EFAULT, True
            self.write_bsd_result(thread.context, value, error)
            thread.selection = None
            self.selection_waiters.remove(thread)
            self.ready.append(thread)

    def write_statfs64(self, address, path, is_data):
        info = os.statvfs(path)
        volume = 2 if is_data else 1
        flags = 0x1000 | (0 if is_data else 1)  # MNT_LOCAL | MNT_RDONLY
        data = struct.pack('<Ii5Q6I16s1024s1024s32x',
                           info.f_frsize or info.f_bsize, info.f_bsize,
                           info.f_blocks, info.f_bfree, info.f_bavail, info.f_files, info.f_ffree,
                           volume, 17, 0, 17, flags, 0, b'hfs', b'/private/var' if is_data else b'/',
                           f'/dev/disk0s{volume}'.encode())
        self.cpu.mem_write(address, data)

    def fcntl(self, fd, command, arg):
        self.log(f'BSD fcntl(fd={fd}, command={command})')
        if fd not in self.file_status:
            return errno.EBADF, True
        if command == 0:  # F_DUPFD
            return self.duplicate_fd(fd, arg)
        if command == 1:  # F_GETFD
            return int(fd in self.close_on_exec), False
        if command == 2:  # F_SETFD
            if arg & 1:
                self.close_on_exec.add(fd)
            elif fd in self.guarded_fds:
                return errno.EPERM, True
            else:
                self.close_on_exec.discard(fd)
            return 0, False
        if command == 3:  # F_GETFL
            return self.file_status[fd], False
        if command == 4:  # F_SETFL
            mutable_flags = 0x4 | 0x8 | 0x40  # O_NONBLOCK | O_APPEND | O_ASYNC
            status = self.file_status[fd] & ~mutable_flags | arg & mutable_flags
            for descriptor, file in self.files.items():
                if file is self.files[fd]:
                    self.file_status[descriptor] = status
            return 0, False
        if command in (7, 8, 9):  # F_GETLK, F_SETLK, F_SETLKW
            file = self.files[fd]
            if not isinstance(file, (io.FileIO, io.BufferedReader)):
                return errno.EBADF, True
            if self.filesystem.shared_volume:
                regions = self.vm_regions(arg, 24)
                if not arg or not regions or not all(flags & UC_PROT_READ for _, _, flags in regions):
                    return errno.EFAULT, True
            start, length, _, mode, whence = struct.unpack('<qqihh', self.cpu.mem_read(arg, 24))
            if mode not in (1, 2, 3) or whence not in (0, 1, 2):
                return errno.EINVAL, True
            if command != 7 and ((mode == 3 and not self.file_status[fd] & 3)
                                 or (mode == 1 and self.file_status[fd] & 3 == 1)):
                return errno.EBADF, True
            if self.filesystem.shared_volume:
                return self.record_lock(file, command, arg, start, length, mode, whence)
            if command == 7:
                # Record locks owned by this same guest process never conflict.
                self.cpu.mem_write(arg + 20, struct.pack('<h', 2))  # F_UNLCK
            return 0, False
        return errno.ENOTSUP, True

    def record_lock(self, file, command, arg, start, length, mode, whence):
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode):
            return errno.EBADF, True
        if whence == 1:
            start += file.tell()
        elif whence == 2:
            start += info.st_size
        first = start + min(0, length)
        end = start + max(0, length) if length else RECORD_LOCK_EOF
        if first < 0:
            return errno.EINVAL, True
        if start >= RECORD_LOCK_END or (length and end > RECORD_LOCK_END):
            return errno.EOVERFLOW, True
        key = info.st_dev, info.st_ino
        locks = self.filesystem.data_volume.record_locks
        requested = RecordLock(self.filesystem, self.pid, first, end, mode)
        conflict = locks.conflict(key, requested) if mode != 2 else None
        if command == 7:  # F_GETLK
            if not self.guest_output_is_writable(arg, 24):
                return errno.EFAULT, True
            if conflict is None:
                self.cpu.mem_write(arg + 20, struct.pack('<h', 2))  # F_UNLCK
            else:
                size = 0 if conflict.end == RECORD_LOCK_EOF else conflict.end - conflict.first
                self.cpu.mem_write(arg, struct.pack('<qqihh', conflict.first, size, conflict.pid, conflict.mode, 0))
        elif conflict is not None:
            return (errno.EAGAIN if command == 8 else errno.ENOTSUP), True
        else:
            locks.replace(key, requested)
        return 0, False

    def flock(self, fd, operation):
        mode = operation & ~4  # LOCK_NB
        if mode not in (1, 2, 8):  # LOCK_SH, LOCK_EX, LOCK_UN
            return errno.EINVAL, True
        file = self.files.get(fd)
        if file is None:
            return errno.EBADF, True
        if isinstance(file, SharedDescriptor):
            key = file.backing
        elif isinstance(file, (ConsoleDevice, EventQueue, LocalSocket, NetworkSocket, RandomDevice)):
            return errno.ENOTSUP, True
        else:
            info = file.path.stat() if isinstance(file, GuestDirectory) else os.fstat(file.fileno())
            key = (info.st_dev, info.st_ino)
        lock = self.file_locks.setdefault(key, FileLock())
        self.fd_locks[fd] = key
        self.log(f'BSD flock(fd={fd}, operation=0x{operation:x})')
        if mode == 8:
            lock.holders.pop(fd, None)
            self.wake_flock(lock)
        elif lock.allows(fd, mode):
            lock.holders[fd] = mode
            if mode == 1:
                self.wake_flock(lock)
        elif operation & 4:
            return errno.EWOULDBLOCK, True
        else:
            lock.holders.pop(fd, None)
            self.thread.flock = fd
            lock.waiters.append((fd, mode, self.thread))
            self.wake_flock(lock)
            self.cpu.emu_stop()
        return 0, False

    def wake_flock(self, lock):
        while lock.waiters:
            fd, mode, thread = lock.waiters[0]
            if not lock.allows(fd, mode):
                break
            lock.waiters.popleft()
            lock.holders[fd] = mode
            thread.flock = 0
            self.ready.append(thread)

    def close_flock(self, closed):
        key = self.fd_locks.pop(closed, None)
        if key is None:
            return
        lock = self.file_locks[key]
        lock.holders.pop(closed, None)
        for waiter in tuple(lock.waiters):
            fd, _, thread = waiter
            if fd == closed:
                lock.waiters.remove(waiter)
                thread.flock = 0
                self.write_bsd_result(thread.context, errno.EBADF, True)
                self.ready.append(thread)
        self.wake_flock(lock)
        if not lock.waiters and not lock.holders and key not in self.fd_locks.values():
            del self.file_locks[key]

    def network_descriptor(self, fd):
        file = self.files.get(fd)
        if file is None:
            raise OSError(errno.EBADF, 'invalid socket descriptor')
        if not isinstance(file, NetworkSocket):
            raise OSError(errno.ENOTSOCK, 'descriptor is not a network socket')
        return file

    @property
    def network_online(self):
        return self.network and (self.wifi is None or self.wifi.powered)

    def disconnect_guest_network(self):
        for fd, file in tuple(self.files.items()):
            if isinstance(file, NetworkSocket) and (file.family in (AF_INET, AF_INET6) or file.dns):
                self.close_fd(fd)

    def read_socket_address(self, pointer, length, family):
        if not 2 <= length <= 255:
            raise OSError(errno.EINVAL, 'invalid guest socket address length')
        data = self.cpu.mem_read(pointer, length)
        if data[1] != family:
            raise OSError(errno.EAFNOSUPPORT, 'socket address does not match the socket family')
        return socket_address(data)

    def write_socket_address(self, pointer, length, address, capacity=None):
        if not pointer:
            return
        if capacity is None:
            capacity, = struct.unpack('<I', self.cpu.mem_read(length, 4))
        data = b'\x02\x01' if isinstance(address, (bytes, str)) else pack_address(address)
        if capacity and data:
            self.cpu.mem_write(pointer, data[:capacity])
        self.cpu.mem_write(length, struct.pack('<I', len(data)))

    def socket_connect(self, fd, address, length):
        file = self.files.get(fd)
        if file is None:
            return errno.EBADF, True
        if isinstance(file, NetworkSocket):
            if file.family == AF_LOCAL:
                return errno.EISCONN, True
            peer = self.read_socket_address(address, length, file.family)
            result = file.backend.connect_ex(peer)
            if result != errno.EINPROGRESS:
                return result, bool(result)
            if self.file_status[fd] & NONBLOCK:
                return result, True

            def finish_connect():
                error = file.backend.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                if error:
                    raise OSError(error, os.strerror(error))
                return 0

            return self.block_socket(fd, file, 1, finish_connect)
        if not isinstance(file, LocalSocket):
            return errno.ENOTSOCK, True
        if not 3 <= length <= 255:
            return errno.EINVAL, True
        sock_addr = bytes(self.cpu.mem_read(address, min(length, 106)))
        if sock_addr[1] != 1:
            return errno.EAFNOSUPPORT, True
        path = sock_addr[2:].partition(b'\0')[0]
        self.log(f'BSD connect(fd={fd}, path={path!r})')
        if self.network and path == DNS_PATH:
            if not self.network_online:
                return errno.ENETDOWN, True
            if file.service is not None:
                return errno.EISCONN, True
            if file.socket_type != 1:
                return errno.EPROTONOSUPPORT, True
            resolver = NetworkSocket(AF_LOCAL, 1, backend=open_resolver())
            resolver.dns = True
            resolver.no_sigpipe = file.no_sigpipe
            for descriptor, target in self.files.items():
                if target is file:
                    self.files[descriptor] = resolver
            file.close()
            return 0, False
        launch = self.handle_launch_request if self.device_info is not None else None
        file.connect(path, self.device_info, self.log, launch)
        return 0, False

    def socket_pair(self, family, kind, protocol, address):
        if family != AF_LOCAL:
            return errno.EAFNOSUPPORT, True
        if kind not in (1, 2) or protocol:
            return errno.EPROTONOSUPPORT, True
        descriptors = [fd for fd in range(FD_LIMIT) if fd not in self.files][:2]
        if len(descriptors) != 2:
            return errno.EMFILE, True
        left, right = socket.socketpair(type=socket.SOCK_STREAM if kind == 1 else socket.SOCK_DGRAM)
        try:
            files = NetworkSocket(family, kind, backend=left), NetworkSocket(family, kind, backend=right)
            self.cpu.mem_write(address, struct.pack('<2I', *descriptors))
        except (OSError, UcError):
            left.close()
            right.close()
            raise
        for fd, file in zip(descriptors, files):
            self.files[fd] = file
            self.file_status[fd] = 2
        return 0, False

    def dns_status_descriptor(self, file, address, size):
        if not size:
            return None
        if not file.dns or size != 16:
            raise OSError(errno.EOPNOTSUPP, 'unsupported guest socket control data')
        length, level, kind, descriptor = struct.unpack('<4I', self.cpu.mem_read(address, size))
        if (length, level, kind) != (16, 0xffff, 1):
            raise OSError(errno.EOPNOTSUPP, 'unsupported guest socket control message')
        target = self.files.get(descriptor)
        if not isinstance(target, NetworkSocket) or target.family != AF_LOCAL or target.kind != 1 or target.dns:
            raise OSError(errno.EBADF, 'invalid guest DNS status descriptor')
        return descriptor, target

    def socket_accept(self, fd, address, length):
        file = self.network_descriptor(fd)
        capacity = struct.unpack('<I', self.cpu.mem_read(length, 4))[0] if address else 0

        def accept():
            new_fd = self.free_fd()
            if new_fd is None:
                raise OSError(errno.EMFILE, 'no guest descriptors available')
            connection, peer = file.accept()
            try:
                self.write_socket_address(address, length, peer, capacity)
            except UcError:
                connection.close()
                raise
            self.files[new_fd] = connection
            self.file_status[new_fd] = self.file_status[fd]  # Darwin inherits the listening status flags.
            return new_fd

        return self.socket_io(fd, file, 0, accept)

    def socket_io(self, fd, file, direction, operation, flags=0):
        try:
            return operation(), False
        except BlockingIOError:
            if flags & MSG_DONTWAIT or self.file_status[fd] & NONBLOCK:
                raise
        return self.block_socket(fd, file, direction, operation)

    def block_socket(self, fd, file, direction, operation):
        self.thread.socket_wait = SocketWait(fd, file, direction, operation, file.deadline(direction))
        self.socket_waiters.append(self.thread)
        self.cpu.emu_stop()
        return 0, False

    def finish_socket_wait(self, thread, value, error):
        self.write_bsd_result(thread.context, value, error)
        thread.socket_wait = None
        self.socket_waiters.remove(thread)
        self.ready.append(thread)

    def wake_socket_waiters(self):
        now = guest_clock.monotonic()
        for thread in tuple(self.socket_waiters):
            wait = thread.socket_wait
            try:
                if wait.target.ready(wait.direction):
                    self.finish_socket_wait(thread, wait.complete(), False)
                    continue
            except BlockingIOError:
                pass
            except OSError as exc:
                self.finish_socket_wait(thread, exc.errno, True)
                continue
            except UcError:
                self.finish_socket_wait(thread, errno.EFAULT, True)
                continue
            if wait.deadline is not None and now >= wait.deadline:
                self.finish_socket_wait(thread, errno.EAGAIN, True)

    def socket_option(self, fd, level, name, address, size, *, read):
        file = self.files.get(fd)
        if file is None:
            return errno.EBADF, True
        if isinstance(file, NetworkSocket):
            if read:
                capacity, = struct.unpack('<I', self.cpu.mem_read(size, 4))
                value = file.option(level, name)[:capacity]
                if value:
                    self.cpu.mem_write(address, value)
                self.cpu.mem_write(size, struct.pack('<I', len(value)))
            else:
                if size > 8:
                    return errno.EINVAL, True
                file.option(level, name, bytes(self.cpu.mem_read(address, size)))
            return 0, False
        if not isinstance(file, LocalSocket):
            return errno.ENOTSOCK, True
        if (level, name) != (0xffff, 0x1022):  # SOL_SOCKET / SO_NOSIGPIPE
            return errno.ENOPROTOOPT, True
        if read:
            capacity, = struct.unpack('<I', self.cpu.mem_read(size, 4))
            if capacity < 4:
                return errno.EINVAL, True
            self.cpu.mem_write(address, struct.pack('<I', int(file.no_sigpipe)))
            self.cpu.mem_write(size, struct.pack('<I', 4))
        else:
            if size != 4:
                return errno.EINVAL, True
            file.no_sigpipe = any(self.cpu.mem_read(address, 4))
        return 0, False

    def socket_transfer(self, fd, address, size, flags, peer, peer_length, *, receive):
        file = self.files.get(fd)
        if file is None:
            return errno.EBADF, True
        if size > MAX_IO:
            return errno.EINVAL, True
        if isinstance(file, NetworkSocket):
            host_flags = host_message_flags(flags)
            if receive:
                capacity = struct.unpack('<I', self.cpu.mem_read(peer_length, 4))[0] if peer else 0

                def read():
                    data, sender = file.backend.recvfrom(size, host_flags)
                    if data:
                        self.cpu.mem_write(address, data)
                    self.write_socket_address(peer, peer_length, sender, capacity)
                    return len(data)

                if not size and file.kind == 1:
                    return 0, False
                return self.socket_io(fd, file, 0, read, flags)
            data = bytes(self.cpu.mem_read(address, size)) if size else b''
            if peer:
                destination = self.read_socket_address(peer, peer_length, file.family)
                return self.socket_io(fd, file, 1, lambda: file.backend.sendto(data, host_flags, destination), flags)
            return self.socket_io(fd, file, 1, lambda: file.backend.send(data, host_flags), flags)
        if not isinstance(file, LocalSocket):
            return errno.ENOTSOCK, True
        if flags & ~MSG_DONTWAIT or peer:
            return errno.ENOTSUP, True
        if receive:
            data = file.read(size)
            self.cpu.mem_write(address, data)
            return len(data), False
        return file.write(bytes(self.cpu.mem_read(address, size))), False

    def socket_buffers(self, address, count):
        if count > FD_LIMIT:
            raise OSError(errno.EINVAL, 'too many guest socket buffers')
        buffers = tuple(struct.iter_unpack('<2I', self.cpu.mem_read(address, count * 8))) if count else ()
        size = sum(length for _, length in buffers)
        if size > MAX_IO:
            raise OSError(errno.EINVAL, 'guest socket message is too large')
        return buffers, size

    def write_vectors(self, buffers, data):
        offset = 0
        for pointer, capacity in buffers:
            part = data[offset:offset + capacity]
            if part:
                self.cpu.mem_write(pointer, part)
            offset += len(part)

    def socket_vectors(self, fd, address, flags, *, receive):
        file = self.files.get(fd)
        if file is None:
            return errno.EBADF, True
        if not isinstance(file, (LocalSocket, NetworkSocket)):
            return errno.ENOTSOCK, True
        name, name_size, vector, count, control, control_size, _ = struct.unpack('<7I', self.cpu.mem_read(address, 28))
        buffers, size = self.socket_buffers(vector, count)
        if isinstance(file, NetworkSocket):
            host_flags = host_message_flags(flags)
            if receive:

                def read_message():
                    data, _, returned_flags, sender = file.backend.recvmsg(size, 0, host_flags)
                    self.write_vectors(buffers, data)
                    self.write_socket_address(name, address + 4, sender, name_size)
                    self.cpu.mem_write(address + 20, struct.pack('<2I', 0, guest_message_flags(returned_flags)))
                    return len(data)

                if not size and file.kind == 1:
                    return 0, False
                return self.socket_io(fd, file, 0, read_message, flags)
            parts = tuple(bytes(self.cpu.mem_read(pointer, length)) for pointer, length in buffers if length)
            status_descriptor = self.dns_status_descriptor(file, control, control_size)
            peer = self.read_socket_address(name, name_size, file.family) if name else None

            def send_message():
                ancillary = []
                if status_descriptor is not None:
                    descriptor, target = status_descriptor
                    if self.files.get(descriptor) is not target:
                        raise OSError(errno.EBADF, 'closed guest DNS status descriptor')
                    ancillary = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array('i', [target.fileno()]))]
                if peer is not None:
                    return file.backend.sendmsg(parts, ancillary, host_flags, peer)
                return file.backend.sendmsg(parts, ancillary, host_flags)

            return self.socket_io(fd, file, 1, send_message, flags)
        if flags & ~MSG_DONTWAIT or name or name_size or (control_size and not receive):
            return errno.ENOTSUP, True
        if not receive:
            data = b''.join(self.cpu.mem_read(pointer, length) for pointer, length in buffers if length)
            return file.write(data), False
        data = file.read(size)
        self.write_vectors(buffers, data)
        self.cpu.mem_write(address + 20, bytes(8))  # no control messages or receive flags
        return len(data), False

    def positioned_io(self, fd, address, size, low, high, *, write):
        file = self.files.get(fd)
        if not isinstance(file, (io.FileIO, io.BufferedReader)):
            return errno.EBADF, True
        status = self.file_status[fd] & 3
        if (write and status == 0) or (not write and status == 1):
            return errno.EBADF, True
        offset = low | high << 32
        if offset + size > 2**63 - 1 or address + size > 2**32:
            return errno.EINVAL, True
        copied = 0
        while copied < size:
            chunk = min(MAX_IO, size - copied)
            try:
                if write:
                    data = self.cpu.mem_read(address + copied, chunk)
                    count = os.pwrite(file.fileno(), data, offset + copied)
                else:
                    data = os.pread(file.fileno(), chunk, offset + copied)
                    self.cpu.mem_write(address + copied, data)
                    count = len(data)
            except (OSError, UcError) as error:
                if not copied:
                    return (error.errno if isinstance(error, OSError) else errno.EFAULT), True
                break
            copied += count
            if count < chunk:
                break
        self.log(f'BSD {"pwrite" if write else "pread"}(fd={fd}, offset=0x{offset:x}) -> {copied}')
        return copied, False

    def psynch_mutex(self, syscall, addr, lock, unlock, _, __, flags):
        if not addr or addr % 4:
            return errno.EINVAL, True
        lock &= PTHREAD_SEQ_MASK
        unlock &= PTHREAD_SEQ_MASK
        first_fit = bool(flags & PTHREAD_MUTEX_FIRSTFIT)
        mutex = self.mutexes.setdefault(addr, MutexWait())

        def grant(sequence):
            # Sequence numbers wrap at 24 bits. The forward distance is relative
            # to the generation being granted, not to zero.
            generations = [sequence] + [number for number, _ in mutex.waiters]
            latest = max(generations, key=lambda number: (number - sequence) & PTHREAD_SEQ_MASK)
            return latest | PTHREAD_MUTEX_GRANTED

        if syscall == 301:  # psynch_mutexwait
            if mutex.prepost is not None and (first_fit or lock == mutex.prepost):
                mutex.prepost = None
                return grant(lock), False
            if not first_fit and any(number == lock for number, _ in mutex.waiters):
                return errno.EBUSY, True
            self.thread.mutex = addr
            mutex.waiters.append((lock, self.thread))
            self.log(f'BSD psynch_mutexwait(0x{addr:x}, gen=0x{lock:x}) blocked thread {self.thread.tid}')
            self.cpu.emu_stop()
            return 0, False

        next_generation = (unlock + PTHREAD_SEQ_INC) & PTHREAD_SEQ_MASK
        for index, (number, thread) in enumerate(mutex.waiters):
            if first_fit or number == next_generation:
                del mutex.waiters[index]
                self.write_bsd_result(thread.context, grant(number), False)
                thread.mutex = 0
                self.ready.append(thread)
                self.log(f'BSD psynch_mutexdrop(0x{addr:x}) woke thread {thread.tid}')
                if not mutex.waiters and mutex.prepost is None:
                    del self.mutexes[addr]
                return 0, False
        mutex.prepost = lock if first_fit else next_generation
        return (lock | PTHREAD_MUTEX_PREPOST if first_fit else 0), False

    def psynch_condition(self, syscall, args):
        if len(args) != 7:
            return errno.EINVAL, True
        addr, sequence, _, arg3, arg4, arg5, arg6 = args
        if not addr or addr % 4:
            return errno.EINVAL, True
        sequence &= PTHREAD_SEQ_MASK
        if syscall == 305:  # psynch_cvwait
            # The ARM wrapper reserves four words and copies the first
            # three stack operands to r4-r6. The tail remains on the stack.
            tail = self.cpu.reg_read(UC_ARM_REG_SP) + 28
            flags, seconds, nanoseconds = struct.unpack('<IqI', self.cpu.mem_read(tail, 16))
            nanoseconds &= 0x3FFFFFFF
            if seconds < 0 or nanoseconds >= 1_000_000_000:
                return errno.EINVAL, True
            if arg4:  # Release the mutex as part of registering the wait.
                _, error = self.psynch_mutex(302, arg4, arg5, arg6, 0, 0, flags)
                if error:
                    return errno.EINVAL, True
            condition = self.conditions.setdefault(addr, ConditionWait())
            if sequence in condition.preposted:
                condition.preposted.remove(sequence)
                return PTHREAD_SEQ_INC | (CV_CLEARED if not condition.preposted else CV_PREPOSTED), False
            self.thread.condition = addr
            if seconds or nanoseconds:
                self.thread.condition_deadline = guest_clock.monotonic() + seconds + nanoseconds / 1_000_000_000
            condition.waiters.append((sequence, self.thread))
            self.log(f'BSD psynch_cvwait(0x{addr:x}) blocked thread {self.thread.tid}')
            self.cpu.emu_stop()
            return 0, False

        condition = self.conditions.setdefault(addr, ConditionWait())
        if syscall == 312:  # psynch_cvclrprepost
            prepost_end = arg5 & PTHREAD_SEQ_MASK
            condition.preposted = {number for number in condition.preposted
                                   if (prepost_end - number) & PTHREAD_SEQ_MASK >= 0x80000000}
            return 0, False
        broadcast = syscall == 303
        previous = (arg4 if broadcast else arg3) & PTHREAD_SEQ_MASK
        target = 0 if broadcast else arg4
        span = (sequence - previous) & PTHREAD_SEQ_MASK
        if span >= 0x80000000 or (broadcast and span > MAX_WORKERS * PTHREAD_SEQ_INC):
            return errno.EINVAL, True
        waiters = [waiter for waiter in condition.waiters
                   if 0 < (waiter[0] - previous) & PTHREAD_SEQ_MASK <= span
                   and (not target or waiter[1].port == target)]
        waiters.sort(key=lambda waiter: (waiter[0] - previous) & PTHREAD_SEQ_MASK)
        if not broadcast:
            waiters = waiters[:1]
        for waiter in waiters:
            condition.waiters.remove(waiter)
            self.resume_condition(waiter[1], 0, False)
        if broadcast:
            granted = {number for number, _ in waiters}
            condition.preposted.update((previous + step) & PTHREAD_SEQ_MASK
                                       for step in range(PTHREAD_SEQ_INC, span + 1, PTHREAD_SEQ_INC)
                                       if ((previous + step) & PTHREAD_SEQ_MASK) not in granted)
        elif not waiters and span and not target:
            condition.preposted.add(sequence)
        state = CV_PREPOSTED if condition.preposted else CV_CLEARED if not condition.waiters else 0
        return len(waiters) * PTHREAD_SEQ_INC | state, False

    def psynch_rwlock(self, syscall, address, lock_gen, unlock_gen, sequence, _flags):
        if not address or address % 4 or lock_gen & (0x08 | 0x10 | 0x20):
            return errno.EINVAL, True  # private read/write operations only
        lock = self.rwlocks.setdefault(address, RWLockWait())
        generation = lock_gen & PTHREAD_SEQ_MASK
        if syscall == 308:  # psynch_rw_unlock
            completed = unlock_gen & PTHREAD_SEQ_MASK
            if lock.last_unlock is not None and (completed - lock.last_unlock) & PTHREAD_SEQ_MASK >= 0x80000000:
                return 0, False
            result, _ = self.grant_rwlock(address, lock, lock_gen, unlock_gen, sequence)
            return result, False

        writer = syscall == 307
        if (not writer and not lock_gen & PTHREAD_RW_WRITER_PENDING and not sequence & PTHREAD_RW_SAVED_WAITERS
                and lock.reader_generation is not None):
            if ((lock.reader_generation - sequence) & PTHREAD_SEQ_MASK) < 0x80000000:
                lock.reader_generation = (lock.reader_generation + PTHREAD_SEQ_INC) & PTHREAD_SEQ_MASK
                return PTHREAD_SEQ_INC | PTHREAD_RW_OVERLAP, False

        lock.waiters.append((generation, writer, self.thread))
        if lock.release_waiting_for is not None:
            result, acquired = self.grant_rwlock(address, lock, *lock.release_waiting_for, current=self.thread)
            if acquired:
                return result, False
        self.thread.mutex = address
        mode = 'write' if writer else 'read'
        self.log(f'BSD psynch_rwlock({mode}, 0x{address:x}) blocked thread {self.thread.tid}')
        self.cpu.emu_stop()
        return 0, False

    def grant_rwlock(self, address, lock, lock_gen, unlock_gen, sequence, *, current=None):
        span = (lock_gen - (unlock_gen & PTHREAD_SEQ_MASK)) & PTHREAD_SEQ_MASK
        if not span or span >= 0x80000000:
            return 0, False
        pending = sorted((((waiter[0] - unlock_gen) & PTHREAD_SEQ_MASK, waiter) for waiter in lock.waiters),
                         key=lambda item: item[0])
        eligible = [waiter for distance, waiter in pending if 0 < distance <= span]
        if len(eligible) < span // PTHREAD_SEQ_INC:
            previous = lock.release_waiting_for
            if previous is None or (sequence - previous[2]) & PTHREAD_SEQ_MASK < 0x80000000:
                lock.release_waiting_for = (lock_gen, unlock_gen, sequence)
                return lock_gen, False
            return 0, False

        lock.release_waiting_for = None
        lock.last_unlock = sequence & PTHREAD_SEQ_MASK
        candidates = [waiter for _, waiter in pending]
        writer_pending = next((index for index, (_, writer, _) in enumerate(candidates) if writer), len(candidates))
        granted = candidates[:max(1, writer_pending)]
        result = len(granted) * PTHREAD_SEQ_INC
        if writer_pending == 0:
            result |= PTHREAD_MUTEX_GRANTED
            lock.reader_generation = None
        else:
            lock.reader_generation = (sequence + result) & PTHREAD_SEQ_MASK if writer_pending == len(candidates) else None
        if any(writer for _, writer, _ in candidates[len(granted):]):
            result |= PTHREAD_RW_WRITER_PENDING | 0x01

        acquired = False
        for waiter in granted:
            lock.waiters.remove(waiter)
            thread = waiter[2]
            if thread is current:
                acquired = True
                continue
            self.write_bsd_result(thread.context, result, False)
            thread.mutex = 0
            self.ready.append(thread)
            self.log(f'BSD psynch_rw_unlock(0x{address:x}) woke thread {thread.tid}')
        return result, acquired

    def resume_condition(self, thread, value, error):
        self.write_bsd_result(thread.context, value, error)
        self.log(f'BSD psynch_cvar(0x{thread.condition:x}) woke thread {thread.tid}')
        thread.condition = 0
        thread.condition_deadline = None
        self.ready.append(thread)

    def proc_dirtycontrol(self, pid, flavor, flags):
        if pid != self.pid:
            return errno.ESRCH, True
        if flavor == 1:  # PROC_DIRTYCONTROL_TRACK
            flags &= DIRTY_TRACKED | DIRTY_ALLOWS_IDLE_EXIT
            if flags == DIRTY_ALLOWS_IDLE_EXIT:
                return errno.EINVAL, True
            self.process_dirty |= flags
        elif flavor == 2:  # PROC_DIRTYCONTROL_SET
            if not self.process_dirty & DIRTY_TRACKED:
                return errno.EINVAL, True
            if bool(self.process_dirty & DIRTY_IS_DIRTY) == bool(flags):
                return errno.EALREADY, True
            self.process_dirty ^= DIRTY_IS_DIRTY
        elif flavor == 3:  # PROC_DIRTYCONTROL_GET
            return self.process_dirty, False
        else:
            return errno.EINVAL, True
        self.log(f'BSD proc_dirtycontrol(pid={pid}, flavor={flavor}, flags=0x{flags:x})')
        return 0, False

    def kevent(self, syscall, args):
        layout = KEVENT32 if syscall == 363 else KEVENT64
        fixed = 6 if syscall == 363 else 7
        if len(args) < fixed:
            return errno.EINVAL, True
        fd, changes, change_count, events, event_count = args[:5]
        queue = self.files.get(fd)
        if not isinstance(queue, EventQueue):
            return errno.EBADF, True
        try:
            count = queue.submit(self.cpu, layout, changes, change_count, events, event_count,
                                 args[fixed - 1], self.log, thread=self.thread)
        except UcError:
            return errno.EFAULT, True
        except ValueError as exc:
            raise ValueError(f'{self.location(self.trap_pc)}: {exc}') from exc
        if isinstance(count, EventWait):
            self.thread.event_wait = count
            self.event_waiters.append(self.thread)
            self.cpu.emu_stop()
            self.log(f'kevent(fd={fd}) blocked thread {self.thread.tid}')
            return 0, False
        self.log(f'BSD {"kevent" if syscall == 363 else "kevent64"}(fd={fd}) -> {count}')
        return count, False

    def send_guest_signal(self, pid, signal):
        if not 0 <= signal < DARWIN_NSIG:
            return errno.EINVAL, True
        if not 0 < pid < 2**31:
            return errno.ENOTSUP, True  # Process group delivery.
        if self.guest_processes.get(pid, -1) is not None:
            return errno.ESRCH, True
        if signal == 0:
            return 0, False
        # An explicit SIG_IGN needs no ARM signal frame. Kqueues still receive it.
        if pid != self.pid or self.signal_actions.get(signal, (0,))[0] != DARWIN_SIG_IGN:
            return errno.ENOTSUP, True
        for queue in {file for file in self.files.values() if isinstance(file, EventQueue)}:
            queue.deliver_signal(signal)
        return 0, False

    def file_attributes(self, name, attributes, output, capacity, options):
        bitmap_count, _, common, volume, directory, file, fork = struct.unpack(
            '<2H5I', self.cpu.mem_read(attributes, 24)
        )
        path = self.cstring(name)
        self.log(f'BSD getattrlist({path!r}, common=0x{common:x}, volume=0x{volume:x}, '
                 f'dir=0x{directory:x}, file=0x{file:x}, fork=0x{fork:x}, options=0x{options:x})')
        if bitmap_count != 5 or capacity < 4:
            return errno.EINVAL, True
        supported_common = 0x8803ceab | 0x8627de2f
        if (options & ~13 or (options & 8 and not common & 0x80000000)
                or common & ~supported_common or directory & ~5
                or file & ~0x3601 or volume or fork):
            return errno.ENOTSUP, True
        guest_file = self.guest_path(path, follow_final=not options & 1)  # FSOPT_NOFOLLOW
        status = guest_file.lstat()
        fixed = bytearray()
        references = []
        is_directory = stat.S_ISDIR(status.st_mode)
        if common & 0x80000000:  # ATTR_CMN_RETURNED_ATTRS
            fixed.extend(struct.pack('<5I', common, volume, directory if is_directory else 0,
                                     0 if is_directory else file, fork))
        if common & 0x0c000081:  # Name, parent object/ID or full path
            absolute = Path(self.filesystem.absolute_name(path, follow_final=not options & 1))
        if common & 1:  # ATTR_CMN_NAME
            references.append((len(fixed), os.fsencode(absolute.name or '/') + b'\0'))
            fixed.extend(bytes(8))
        if common & 2:  # ATTR_CMN_DEVID
            fixed.extend(struct.pack('<I', status.st_dev & 0xffffffff))
        if common & 4:  # ATTR_CMN_FSID
            fixed.extend(struct.pack('<2I', status.st_dev & 0xffffffff, status.st_dev >> 32))
        if common & 8:  # ATTR_CMN_OBJTYPE
            vnode_types = {stat.S_IFREG: 1, stat.S_IFDIR: 2, stat.S_IFBLK: 3, stat.S_IFCHR: 4,
                           stat.S_IFLNK: 5, stat.S_IFSOCK: 6, stat.S_IFIFO: 7}
            fixed.extend(struct.pack('<I', vnode_types.get(stat.S_IFMT(status.st_mode), 0)))
        if common & 32:  # ATTR_CMN_OBJID
            fixed.extend(struct.pack('<2I', status.st_ino & 0xffffffff, getattr(status, 'st_gen', 0)))
        if common & 0x80:  # ATTR_CMN_PAROBJID
            parent = self.guest_path(str(absolute.parent)).stat()
            fixed.extend(struct.pack('<2I', parent.st_ino & 0xffffffff, getattr(parent, 'st_gen', 0)))
        birth = getattr(status, 'st_birthtime_ns', status.st_mtime_ns)
        for flag, timestamp in ((0x200, birth), (0x400, status.st_mtime_ns),
                                (0x800, status.st_ctime_ns), (0x1000, status.st_atime_ns)):
            if common & flag:
                fixed.extend(struct.pack('<2I', *divmod(timestamp, 1_000_000_000)))
        if common & 0x4000:  # ATTR_CMN_FNDRINFO
            fixed.extend(bytes(32))
        user, group = self.filesystem.owner(status)
        for flag, value in ((0x8000, user), (0x10000, group), (0x20000, status.st_mode)):
            if common & flag:
                fixed.extend(struct.pack('<I', value))
        if common & 0x40000:  # ATTR_CMN_FLAGS
            fixed.extend(struct.pack('<I', getattr(status, 'st_flags', 0)))
        if common & 0x200000:  # ATTR_CMN_USERACCESS
            access = 7 if self.filesystem.base_path(path, follow_final=not options & 1).is_relative_to(
                self.root / 'private/var') else 5
            fixed.extend(struct.pack('<I', access))
        if common & 0x02000000:  # ATTR_CMN_FILEID
            fixed.extend(struct.pack('<Q', status.st_ino))
        if common & 0x04000000:  # ATTR_CMN_PARENTID
            parent = self.guest_path(str(absolute.parent)).stat()
            fixed.extend(struct.pack('<Q', parent.st_ino))
        if common & 0x08000000:  # ATTR_CMN_FULLPATH
            references.append((len(fixed), os.fsencode(str(absolute)) + b'\0'))
            fixed.extend(bytes(8))
        if is_directory:
            if directory & 1:  # ATTR_DIR_LINKCOUNT
                fixed.extend(struct.pack('<I', status.st_nlink))
            if directory & 4:  # ATTR_DIR_MOUNTSTATUS
                base = self.filesystem.base_path(path, follow_final=not options & 1)
                is_mount = base.relative_to(self.root).parts in ((), ('private', 'var'))
                fixed.extend(struct.pack('<I', int(is_mount)))
        else:
            if file & 1:  # ATTR_FILE_LINKCOUNT
                fixed.extend(struct.pack('<I', status.st_nlink))
            if file & 0x200:  # ATTR_FILE_DATALENGTH
                fixed.extend(struct.pack('<Q', status.st_size))
            if file & 0x400:  # ATTR_FILE_DATAALLOCSIZE
                fixed.extend(struct.pack('<Q', status.st_blocks * 512))
            if file & 0x1000:  # ATTR_FILE_RSRCLENGTH
                fixed.extend(struct.pack('<Q', 0))
            if file & 0x2000:  # ATTR_FILE_RSRCALLOCSIZE
                fixed.extend(struct.pack('<Q', 0))
        extra = bytearray()
        for offset, value in references:
            struct.pack_into('<2I', fixed, offset, len(fixed) + len(extra) - offset, len(value))
            extra.extend(value)
            extra.extend(bytes(-len(value) % 4))
        size = 4 + len(fixed) + len(extra)
        reported = size if options & 4 else min(capacity, size)  # FSOPT_REPORT_FULLSIZE
        self.cpu.mem_write(output, (struct.pack('<I', reported) + fixed + extra)[:capacity])
        return 0, False

    def map_anonymous(self, length, protection, *, shared_pointer=None, alignment=PAGE, minimum=0):
        size = (length + PAGE - 1) & -PAGE
        start = (max(self.next_mapping, minimum) + alignment - 1) & -alignment
        for first, last, _ in sorted(self.cpu.mem_regions()):
            if start > last:
                continue
            if start + size <= first:
                break
            start = (last + alignment) & -alignment
        if not size or start + size > MAPPING_END:
            for file in self.files.values():
                if isinstance(file, EventQueue):
                    file.vm_pressure()
            raise OSError(errno.ENOMEM, 'guest mapping space exhausted')
        if shared_pointer is not None:
            self.cpu.mem_map_ptr(start, size, protection, shared_pointer)
        else:
            self.cpu.mem_map(start, size, protection)
        self.next_mapping = start + size
        return start

    def map_guest_vm(self, address, size, mask, flags, protection, maximum, *, shared_pointer=None):
        flags &= 0x00ffffff  # The upper byte is a Darwin VM allocation tag.
        if (not size or mask & (mask + 1) or flags & ~1
                or maximum & ~UC_PROT_ALL or protection & ~maximum):
            return 4, 0  # KERN_INVALID_ARGUMENT
        rounded = (size + PAGE - 1) & -PAGE
        if rounded > MEMORY_SIZE:
            return 3, 0
        try:
            if flags & 1:  # VM_FLAGS_ANYWHERE
                address = self.map_anonymous(size, protection, alignment=max(mask + 1, PAGE),
                                             minimum=address, shared_pointer=shared_pointer)
            else:
                address &= -PAGE
                if not PAGE <= address <= 2**32 - rounded or address & mask:
                    return 1, 0  # KERN_INVALID_ADDRESS
                if shared_pointer is None:
                    self.cpu.mem_map(address, rounded, protection)
                else:
                    self.cpu.mem_map_ptr(address, rounded, protection, shared_pointer)
        except (OSError, UcError):
            return 3, 0  # KERN_NO_SPACE
        if maximum != UC_PROT_ALL:
            self.vm_max_protection.update(dict.fromkeys(range(address, address + rounded, PAGE), maximum))
        self.log(f'Mach vm_map(size=0x{size:x}, mask=0x{mask:x}) -> 0x{address:x}')
        return 0, address

    def make_memory_entry(self, size, offset, permission, parent):
        named_create, purgeable = 0x20000, 0x40000
        protection = permission & UC_PROT_ALL
        if not parent and not permission & named_create and size and protection:
            # An entry for memory the task already has. libxpc makes one to hand a large piece of
            # data to another process; the entry gets a copy, which is all a reader can tell.
            first = offset & -PAGE
            rounded = ((offset + size + PAGE - 1) & -PAGE) - first
            if offset >= 2**32 or rounded > MEMORY_SIZE - self.memory_entry_bytes:
                return 3, 0, 0
            try:
                contents = bytes(self.cpu.mem_read(first, rounded))
            except UcError:
                return 1, 0, 0  # KERN_INVALID_ADDRESS
            try:
                # The receiver maps its copy with whatever maximum protection it likes.
                entry = MachMemoryEntry(rounded, UC_PROT_READ | UC_PROT_WRITE, False)
            except OSError:
                return 3, 0, 0
            entry.buffer[:rounded] = contents
            port = self.allocate_port()
            self.send_rights[port] = 1
            self.memory_entries[port] = entry
            self.memory_entry_bytes += rounded
            self.log(f'Mach mach_make_memory_entry_64(address=0x{offset:x}, size=0x{rounded:x}) -> 0x{port:x}')
            return 0, port, rounded
        if (parent or offset or not permission & named_create
                or permission & ~(named_create | purgeable | UC_PROT_ALL)
                or (permission & purgeable and not protection & UC_PROT_WRITE)):
            return 4, 0, 0
        rounded = (size + PAGE - 1) & -PAGE
        if not rounded:
            return 0, 0, 0
        if rounded > MEMORY_SIZE - self.memory_entry_bytes:
            return 3, 0, 0
        try:
            entry = MachMemoryEntry(rounded, protection, bool(permission & purgeable))
        except OSError:
            return 3, 0, 0
        port = self.allocate_port()
        self.send_rights[port] = 1
        self.memory_entries[port] = entry
        self.memory_entry_bytes += rounded
        self.log(f'Mach mach_make_memory_entry_64(size=0x{rounded:x}, permission=0x{permission:x}) -> 0x{port:x}')
        return 0, port, rounded

    def map_guest_memory_entry(self, port, offset, copy, address, size, mask, flags, protection, maximum):
        entry = self.memory_entries.get(port)
        rounded = (size + PAGE - 1) & -PAGE
        if (entry is None or not self.send_rights[port] or not rounded
                or offset % PAGE or offset + rounded > entry.length):
            self.log(f'Mach vm_map of entry 0x{port:x} refused: offset=0x{offset:x}, size=0x{size:x}, '
                     f'entry={"none" if entry is None else hex(entry.length)}, rights={self.send_rights[port]}')
            return 4, 0
        if protection & 0x40:  # VM_PROT_IS_MASK: as much of this as the entry allows
            protection &= entry.protection
            maximum &= entry.protection
        if (protection | maximum) & ~entry.protection:
            self.log(f'Mach vm_map of entry 0x{port:x} refused: protection 0x{protection:x}/0x{maximum:x}')
            return 2, 0  # KERN_PROTECTION_FAILURE
        pointer = None if copy else entry.pointer(offset)
        status, address = self.map_guest_vm(address, size, mask, flags, protection, maximum,
                                            shared_pointer=pointer)
        if status:
            return status, 0
        if copy:
            for start in range(0, rounded, MAX_IO):
                self.cpu.mem_write(address + start, entry.buffer[offset + start:offset + min(start + MAX_IO, rounded)])
        else:
            entry.ranges.append((address, address + rounded))
        return 0, address

    def release_unused_memory_entry(self, port):
        entry = self.memory_entries.get(port)
        if entry is not None and not self.send_rights[port] and not entry.ranges:
            del self.memory_entries[port]
            self.memory_entry_bytes -= entry.length
            entry.close()

    def map_shared_memory(self, file, flags, offset, length, protection):
        backing = file.backing
        capacity = (backing.length + PAGE - 1) & -PAGE
        if flags != 1 or not capacity or offset + length > capacity:
            return errno.EINVAL, True
        if protection & UC_PROT_WRITE and not file.allow_write:
            return errno.EACCES, True
        address = self.map_anonymous(length, protection, shared_pointer=backing.pointer(offset))
        self.shared_vm_ranges.append((address, address + ((length + PAGE - 1) & -PAGE)))
        self.log(f'BSD mmap(shared memory, size=0x{length:x}) -> 0x{address:x}')
        return address, False

    def map_file(self, file, offset, length, protection, *, fixed=None):
        if fixed is None:
            address = self.map_anonymous(length, protection)
        else:
            address = fixed
            self.deallocate_memory(address, length)
            self.cpu.mem_map(address, (length + PAGE - 1) & -PAGE, protection)
        try:
            cursor = 0
            while cursor < length:
                data = os.pread(file.fileno(), min(MAX_IO, length - cursor), offset + cursor)
                if not data:
                    break
                self.cpu.mem_write(address + cursor, data)
                cursor += len(data)
        except (OSError, UcError):
            self.deallocate_memory(address, length)
            raise
        return address

    def map_file_view(self, file, offset, length, protection, *, readonly=False):
        size = (length + PAGE - 1) & -PAGE
        view = FileView(file, offset, size, readonly=readonly)
        try:
            address = self.map_anonymous(size, protection, shared_pointer=view.pointer)
        except (OSError, UcError):
            view.close()
            raise
        try:
            view.attach(self.cpu, address, size)
            if readonly:
                view.refresh(address, address + size)
        except (OSError, UcError):
            view.close()
            self.deallocate_memory(address, size)
            raise
        if readonly:
            self.vm_max_protection.update((page, UC_PROT_READ) for page in range(address, address + size, PAGE))
        self.file_views.append(view)
        self.filesystem.data_volume.file_views.add(view)
        return address

    def close_file_view(self, view):
        self.file_views.remove(view)
        self.filesystem.data_volume.file_views.remove(view)
        view.close()

    def refresh_readonly_file_views(self):
        for view in self.file_views:
            if view.read_descriptor is not None:
                view.flush()

    def check_file_resize(self, info, length):
        identity = info.st_dev, info.st_ino
        if any(view.identity == identity and length < view.end for view in self.filesystem.data_volume.file_views):
            raise OSError(errno.EBUSY, 'cannot truncate a file across an active shared mapping')

    def sysctl(self, name, count, output, size_pointer, new, new_size):
        if not 1 <= count <= 16 or not size_pointer:
            return errno.EINVAL, True
        mib = struct.unpack(f'<{count}I', self.cpu.mem_read(name, 4 * count))
        self.log(f'BSD sysctl(mib={mib})')
        firmware = self.firmware or IOS5
        values = {
            (1, 1): b'Darwin\0',
            (1, 2): os.fsencode(firmware.darwin) + b'\0',
            (1, 10): b'portquarry\0',
            (1, 29): struct.pack('<I', FD_LIMIT),
            (1, 35): struct.pack('<I', STACK_TOP),
            (1, 65): os.fsencode(firmware.build) + b'\0',
            (6, 1): b'iPhone3,1\0',
            (6, 2): b'N90AP\0',
            (6, 3): struct.pack('<I', 1),
            (6, 7): struct.pack('<I', PAGE),
            (6, 24): struct.pack('<Q', MEMORY_SIZE),
            (6, 25): struct.pack('<I', 1),
        }
        if mib == (0, 3):  # sysctl.name2oid, used by the original sysctlbyname wrapper
            if not new or not 1 <= new_size <= 128:
                return errno.EINVAL, True
            key = bytes(self.cpu.mem_read(new, new_size)).removesuffix(b'\0')
            names = {
                b'kern.ostype': (1, 1), b'kern.osrelease': (1, 2), b'kern.hostname': (1, 10),
                b'kern.maxfilesperproc': (1, 29), b'kern.usrstack': (1, 35), b'kern.osversion': (1, 65),
                b'hw.machine': (6, 1), b'hw.model': (6, 2), b'hw.ncpu': (6, 3), b'hw.pagesize': (6, 7),
                b'hw.memsize': (6, 24), b'hw.availcpu': (6, 25),
            }
            self.log(f'BSD sysctl.name2oid({key!r})')
            number = names.get(key)
            value = struct.pack('<2I', *number) if number else None
        else:
            if new or new_size:
                return errno.EPERM, True
            value = values.get(mib)
            if len(mib) == 6 and mib[:3] == (4, 17, 0) and mib[4:] == (3, 0):
                # CTL_NET, PF_ROUTE, NET_RT_IFLIST: getifaddrs() never fails on a device.
                value = interface_list(self.network_online, mib[3])
        if value is None:
            return errno.ENOENT, True
        if output:
            capacity, = struct.unpack('<I', self.cpu.mem_read(size_pointer, 4))
            if capacity < len(value):
                return errno.ENOMEM, True
            self.cpu.mem_write(output, value)
        self.cpu.mem_write(size_pointer, struct.pack('<I', len(value)))
        return 0, False

    def allocate_port(self):
        port = self.next_port
        self.next_port += 4
        return port

    def allocate_receive_right(self):
        port = self.allocate_port()
        self.receive_rights[port] = MachPort()
        return port

    def io_registry_port(self, kind):
        if kind is None:
            return 0
        port = self.io_registry.get(kind)
        if port is None:
            port = self.allocate_port()
            self.io_registry[kind] = port
            if kind in self.io_devices:
                self.io_services[port] = self.io_devices[kind]
        return port

    def load_bootstrap_services(self, executable):
        if self.root is None:
            return
        folder = self.guest_path('/System/Library/LaunchDaemons')
        for path in folder.glob('*.plist'):
            try:
                safe_path = self.guest_path('/System/Library/LaunchDaemons/' + path.name)
                with safe_path.open('rb') as source:
                    job = plistlib.load(source)
                if not isinstance(job, dict):
                    continue
                arguments = job.get('ProgramArguments') or ['']
                if job.get('Program', arguments[0]) != executable:
                    continue
                label = job.get('Label')
                if isinstance(label, str):
                    self.launch_jobs[label] = {'Label': label, 'PID': self.pid}
                for name in job.get('MachServices', {}):
                    self.bootstrap_services[name.encode()] = 0
            except (OSError, plistlib.InvalidFileException):
                continue

    def load_device_info(self):
        if self.root is None:
            return
        try:
            self.firmware = read_firmware_profile(self.guest_path(SYSTEM_VERSION))
        except (OSError, ValueError, plistlib.InvalidFileException):
            return
        self.device_info = {
            'ProductType': 'iPhone3,1', 'HardwareModel': 'N90AP', 'DeviceClass': 'iPhone',
            'ProductVersion': self.firmware.version, 'BuildVersion': self.firmware.build,
        }
        self.notifications.states.update(self.power.thermal_states(self.guest_path(THERMAL_PROFILE)))
        self.installation = GuestInstallation(self.filesystem)
        self.install_port = self.allocate_port()
        self.bootstrap_services[INSTALL_SERVICE] = self.install_port
        if self.firmware == IOS6 and BOOKMARKS_SERVICE not in self.bootstrap_services:
            self.web_bookmarks = GuestWebBookmarks(self.allocate_port())
            self.bootstrap_services[BOOKMARKS_SERVICE] = self.web_bookmarks.port
        if self.firmware == IOS6 and self.network:
            volume = self.filesystem.data_volume
            self.wifi = GuestWiFi(self, self.disconnect_guest_network,
                                  powered=volume.wifi_powered,
                                  save_power=lambda powered: setattr(volume, 'wifi_powered', powered))
            self.bootstrap_services[WIFI_SERVICE] = self.wifi.port
            if self.experimental_configd:
                seed_host_wifi_service(self.filesystem)
                self.configd = GuestConfigd(self, self.wifi)
                self.bootstrap_services[CONFIGD_SERVICE] = self.configd.port
                self.sc_helper = GuestSystemConfigurationHelper(self)
                self.bootstrap_services[SC_HELPER_SERVICE] = self.sc_helper.port
        self.surfaces = GuestSurfaces(
            lambda size: self.map_anonymous(size, UC_PROT_READ | UC_PROT_WRITE),
            self.cpu.mem_write,
            wide_addresses=self.firmware == IOS6,
        )
        # Display links drive games and UIKit's own motion, such as a scroll view coasting to a stop.
        # The guest asks for refresh notifications only while a display link is running.
        self.display = MobileDisplay(self.default_layer_id, self.present_display, vsync=self.firmware == IOS6)
        self.io_devices.update({DISPLAY_CLASS: self.display, SURFACE_CLASS: self.surfaces,
                                POWER_ROOT: self.power, BATTERY_CLASS: self.power})
        if self.firmware == IOS6 and self.process_name == b'SpringBoard':
            self.backboard_check_in_port = self.allocate_port()
            self.bootstrap_services[BACKBOARD_CHECK_IN] = self.backboard_check_in_port
            self.workspace = GuestWorkspace(self.allocate_port(), self.send_workspace_message,
                                            self.launch_workspace_application, self.log)
            self.bootstrap_services[WORKSPACE_SERVICE] = self.workspace.port

    def load_trust_service(self):
        try:
            anchors = firmware_anchors(self.guest_path('/usr/libexec/securityd')) + self.trust_anchors
        except (OSError, ValueError) as error:
            self.log(f'guest securityd anchor load failed: {error}')
            return
        self.trust_service = TrustService(anchors)
        self.security_port = self.allocate_port()
        self.bootstrap_services[SECURITY_SERVICE] = self.security_port

    def configure_guest(self):
        if self.device_info is None:
            raise ValueError('--configured requires mounted iPhone3,1 firmware 5.0 (9A334) or 6.0 (10A403)')
        self.device_info.update(ActivationState='Activated', BrickState=False)
        self.io_devices[KEY_STORE_PATH] = GuestKeyStore()
        preferences = {
            'com.apple.purplebuddy': {'SetupDone': True},
            # Keep the virtual panel available and skip background jobs that need telephony and mail services.
            'com.apple.springboard': {
                'SBDisableCABlanking': True,
                'SBDisableIdleSleep': True,
                'SBDisableMailAutoLaunch': True,
                'SBDisablePhoneAutoLaunch': True,
                'SBDisablePhoneRelaunch': True,
            },
        }
        if self.firmware == IOS6:
            # The stock iOS 6 Setup app records these when completing its setup flow.
            preferences['com.apple.purplebuddy'].update(SetupVersion=2, SetupFinishedAllSteps=True)
        if self.power.battery.show_percentage:
            preferences['com.apple.springboard']['SBShowBatteryPercentage'] = True
        for domain, values in preferences.items():
            path = f'/var/mobile/Library/Preferences/{domain}.plist'
            with self.filesystem.open_writable(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600) as preference:
                plistlib.dump(values, preference)
        if self.process_name == b'SpringBoard' and self.frame is not None:
            seed_icon_cache(self.filesystem, self.installation.all_applications(), self.log)

    def configure_springboard_battery(self, executable):
        if (self.firmware is None or executable.name != 'SpringBoard'
                or executable.resolve() != self.guest_path('/System/Library/CoreServices/SpringBoard.app/SpringBoard')):
            return
        path = '/var/mobile/Library/Preferences/com.apple.springboard.plist'
        try:
            with self.guest_path(path).open('rb') as source:
                preferences = plistlib.load(source)
        except FileNotFoundError:
            preferences = {}
        if not isinstance(preferences, dict):
            raise ValueError('invalid SpringBoard preferences')
        # The virtual gauge already reports capacity on a 0–100 scale. Select the
        # stock display's raw-capacity path independently of percentage visibility.
        preferences['SBShowBatteryLevel'] = True
        if self.power.battery.show_percentage:
            preferences['SBShowBatteryPercentage'] = True
        with self.filesystem.open_writable(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600) as preference:
            plistlib.dump(preferences, preference)

    def app_exited(self, pid, status):
        for label, job in self.launch_jobs.copy().items():
            if pid != self.pid and job.get('PID') == pid:
                self.guest_processes[pid] = status
                del self.launch_jobs[label]
                self.log(f'guest app {pid} exited with wait status {status}')
                if self.workspace is not None:
                    try:
                        self.workspace.app_exit(pid, status)
                    except (ValueError, BufferError) as error:
                        self.log(f'BackBoard workspace exit delivery failed: {error}')

    def app_ready(self, pid):
        if self.workspace is not None and pid in self.guest_processes and self.guest_processes[pid] is None:
            try:
                self.workspace.app_ready(pid)
            except (ValueError, BufferError) as error:
                self.log(f'BackBoard workspace readiness delivery failed: {error}')

    def launch_workspace_application(self, bundle):
        if self.launch_job is None:
            return 0
        if bundle == SETTINGS:
            program = SETTINGS_PROGRAM
        else:
            record = self.installation.all_applications().get(bundle) if self.installation is not None else None
            if record is None:
                return 0
            program = f"{record['Path']}/{record['CFBundleExecutable']}"
        label = f'UIKitApplication:{bundle}[backboard]'
        self.log(f'BackBoard workspace requested {label!r}, executable={program!r}')
        pid = self.launch_job(label, program, self.shared_memory)
        if 0 < pid <= 32767:
            self.launch_jobs[label] = {'Label': label, 'PID': pid, 'Program': program}
            self.guest_processes[pid] = None
            return pid
        return 0

    def handle_launch_request(self, request):
        if request == 'GetJobs':
            return self.launch_jobs
        if not isinstance(request, dict) or len(request) != 1:
            return errno.EINVAL
        command, argument = next(iter(request.items()))
        self.log(f'liblaunch {command}')
        if command == 'GetJob' and isinstance(argument, str):
            return self.launch_jobs.get(argument, errno.ESRCH)
        if command == 'SubmitJob' and isinstance(argument, dict):
            label = argument.get('Label')
            argv = argument.get('ProgramArguments')
            if not isinstance(label, str) or not isinstance(argv, list) or not argv or not isinstance(argv[0], str):
                return errno.EINVAL
            self.log(f'liblaunch requested {label!r}, executable={argv[0]!r}')
            if label in self.launch_jobs:
                return errno.EEXIST
            if self.launch_job is not None:
                pid = self.launch_job(label, argv[0], self.shared_memory)
                if pid > 0:
                    self.launch_jobs[label] = {'Label': label, 'PID': pid, 'Program': argv[0]}
                    self.guest_processes[pid] = None
                    return 0
            return errno.ENOTSUP
        return errno.ENOTSUP

    def seed_launch_services_store(self, dyld, limit):
        if dyld is None or self.guest_path(LAUNCH_SERVICES_STORE).is_file():
            return
        try:
            image = read_image(self.guest_path(LAUNCH_SERVICES_DAEMON))
            # Cold enumeration of the stock bundles runs in a separate ARM guest.
            builder = LaunchServicesBootstrap(root=self.root, configured=True, installed_apps=self.installed_apps,
                                              timeout=min(120, self.timeout))
            builder.run(image, dyld, [LAUNCH_SERVICES_DAEMON], limit)
            if builder.store is None:
                raise ValueError('original lsd exited without a LaunchServices store')
            _, path = self.filesystem.writable_path(LAUNCH_SERVICES_STORE)
            path.write_bytes(builder.store)
        except (OSError, ValueError, UcError) as error:
            self.log(f'native LaunchServices cache unavailable: {error}')
        else:
            self.log(f'loaded native LaunchServices cache ({len(builder.store)} bytes)')

    def default_layer_id(self):
        if self.default_surface is None:
            width, height = self.display.width, self.display.height
            self.default_surface = self.surfaces.create(width, height, width * 4, 4, BGRA)
            self.log(f'IOSurface default framebuffer backing -> 0x{self.default_surface.address:x}')
        return self.default_surface.identifier

    def extended_attribute(self, syscall, args):
        """getxattr, setxattr, removexattr, listxattr and their descriptor forms.

        The attributes are kept with the data volume for as long as the session lasts, by the
        identity of the host file; the photo library tags a picture this way while importing it.
        """
        by_descriptor = syscall in (235, 237, 239, 241)
        listing = syscall in (240, 241)
        try:
            if by_descriptor:
                file = self.files.get(args[0])
                if file is None:
                    return errno.EBADF, True
                info = os.fstat(file.fileno())
            else:
                options = args[3] if listing else args[2] if syscall == 238 else args[5]
                info = self.guest_path(self.cstring(args[0]), follow_final=not options & 1).stat()
        except (OSError, AttributeError, ValueError):
            return errno.ENOENT if not by_descriptor else errno.ENOTSUP, True
        store = self.filesystem.data_volume.attributes.setdefault((info.st_dev, info.st_ino), {})
        if listing:
            names = b''.join(name + b'\0' for name in store)
            buffer, size = args[1:3]
            if buffer and size:
                if size < len(names):
                    return errno.ERANGE, True
                self.cpu.mem_write(buffer, names)
            return len(names), False
        name = self.cstring(args[1]).encode()
        if syscall in (238, 239):
            if store.pop(name, None) is None:
                return 93, True  # ENOATTR
            return 0, False
        value, size = args[2:4]
        if syscall in (236, 237):
            if size > 1024 * 1024:
                return errno.E2BIG, True
            store[name] = bytes(self.cpu.mem_read(value, size)) if size else b''
            self.log(f'BSD setxattr({name!r}, {size} bytes)')
            return 0, False
        data = store.get(name)
        if data is None:
            return 93, True
        if value and size:
            if size < len(data):
                return errno.ERANGE, True
            self.cpu.mem_write(value, data)
        return len(data), False

    def owns_service(self, name):
        """True for a service that an app may check in by itself: one named after its own bundle."""
        if self.bundle_identifier is None:
            self.bundle_identifier = b''
            try:
                with (self.guest_path(os.fsdecode(self.process_path[:-1])).parent / 'Info.plist').open('rb') as source:
                    identifier = plistlib.load(source).get('CFBundleIdentifier')
                if isinstance(identifier, str) and identifier.count('.') >= 2:
                    self.bundle_identifier = identifier.encode()
            except (OSError, ValueError, plistlib.InvalidFileException):
                pass
        identifier = self.bundle_identifier
        return bool(identifier) and self.process_name != b'SpringBoard' and name.startswith(identifier + b'.')

    def show_display_surface(self):
        """Hand the frame sink what the window server last put on the display."""
        surface = self.surfaces.surfaces.get(self.displayed_surface)
        if surface is not None and self.frame is not None:
            self.frame.capture(surface, self.cpu.mem_read)

    def present_display(self, layer_ids, *, from_gles=False):
        with guest_profile.section('frame'):
            return self.present_display_now(layer_ids, from_gles=from_gles)

    def present_display_now(self, layer_ids, *, from_gles=False):
        if any(identifier not in self.surfaces.surfaces for identifier in layer_ids):
            return False
        if len(layer_ids) == 1:
            self.displayed_surface = layer_ids[0]
        if self.uikit_window_presents_frames:
            self.uikit_frame_pending = True
        elif self.frame is not None and len(layer_ids) == 1:
            surface = self.surfaces.surfaces[layer_ids[0]]
            if ((surface.width, surface.height) == (self.display.width, self.display.height)
                    and surface.bytes_per_element == 4 and surface.pixel_format == BGRA):
                painted = self.frame.capture(surface, self.cpu.mem_read)
                if painted:
                    self.log(f'display submitted IOSurface {surface.identifier} to {self.frame.path}')
                    if self.stop_on_frame and (from_gles or not self.host_gles1):
                        self.reached_frame = True
                        self.cpu.emu_stop()
        return True

    def move_port_member(self, member, group):
        if member not in self.receive_rights or (group and group not in self.port_sets):
            return 4  # KERN_INVALID_ARGUMENT
        for old_group in self.port_memberships.pop(member, ()):
            self.port_sets[old_group].remove(member)
        if group:
            self.change_port_membership(member, group, insert=True)
        self.log(f'Mach port_move_member(0x{member:x}, 0x{group:x})')
        return 0

    def change_port_membership(self, member, group, *, insert):
        members = self.port_sets.get(group)
        if members is None:
            return 17  # KERN_INVALID_RIGHT
        if member not in self.receive_rights:
            return 20  # KERN_INVALID_CAPABILITY
        if insert:
            if member in members:
                return 11  # KERN_ALREADY_IN_SET
            members.add(member)
            self.port_memberships.setdefault(member, set()).add(group)
        else:
            if member not in members:
                return 12  # KERN_NOT_IN_SET
            members.remove(member)
            groups = self.port_memberships[member]
            groups.remove(group)
            if not groups:
                del self.port_memberships[member]
        operation = 'insert' if insert else 'extract'
        self.log(f'Mach port_{operation}_member(0x{member:x}, 0x{group:x})')
        return 0

    def destroy_port(self, name, *, keep_send_refs=False):
        if name in self.transferred_receivers:
            return 17
        if name in self.port_sets:
            for member in tuple(self.port_sets[name]):
                self.change_port_membership(member, name, insert=False)
            del self.port_sets[name]
        elif name in self.receive_rights:
            self.move_port_member(name, 0)
            backup = self.port_notifications.pop((name, MACH_NOTIFY_PORT_DESTROYED), None)
            if backup is not None and backup[0] in self.receive_rights and backup[0] not in self.transferred_receivers:
                recipient = backup[0]
                self.transferred_receivers[name] = recipient
                body = struct.pack('<IIIHBB', 1, name, 0, 0, 16, 0)
                header = MSG_HEADER.pack(0x80001200, MSG_HEADER.size + len(body), 0, recipient, 0,
                                         MACH_NOTIFY_PORT_DESTROYED)
                self.enqueue_mach_message(self.receive_rights[recipient], header + body, kernel=True)
                return 0
            retired = self.receive_rights.pop(name)
            if self.photos_bridge is not None:
                for _, queued, _ in retired.messages:
                    self.photos_bridge.forget_message(self, queued)
                self.photos_bridge.port_closed(self, name)
            if self.installation is not None:
                self.installation.channels.pop(name, None)
            if self.web_bookmarks is not None:
                self.web_bookmarks.close_channel(name)
            if self.photo_privacy is not None:
                self.photo_privacy.channels.pop(name, None)
            if self.workspace is not None:
                alias = self.workspace.close_channel(name)
                if reply_port := self.send_once.get(alias):
                    self.destroy_port(reply_port)
            self.mach_timers.pop(name, None)
            self.send_once = {alias: port for alias, port in self.send_once.items() if port != name}
            self.notifications.remove_port(name)
            self.power.remove_port(name)
            for service, port in self.bootstrap_services.items():
                if port == name:
                    self.bootstrap_services[service] = 0
            for child, recipient in tuple(self.transferred_receivers.items()):
                if recipient == name:
                    del self.transferred_receivers[child]
                    self.destroy_port(child, keep_send_refs=True)
        elif self.dead_names.pop(name, 0):
            return 0
        elif name not in self.send_rights:
            return 15  # KERN_INVALID_NAME
        else:
            return 17  # KERN_INVALID_RIGHT for kernel-owned ports
        count = self.send_rights.pop(name, 0)
        if keep_send_refs and count:
            self.dead_names[name] = count
        for identifier in (MACH_NOTIFY_SEND_POSSIBLE, MACH_NOTIFY_DEAD_NAME):
            request = self.port_notifications.pop((name, identifier), None)
            if request is not None:
                self.post_port_notification(request[0], MACH_NOTIFY_DEAD_NAME if self.dead_names[name]
                                            else MACH_NOTIFY_PORT_DELETED, name)
        self.port_notifications.pop((name, MACH_NOTIFY_NO_SENDERS), None)
        for target, (recipient, _) in list(self.port_notifications.items()):
            if recipient == name:
                del self.port_notifications[target]
        self.log(f'Mach port_destroy(0x{name:x})')
        return 0

    def mach(self, trap, args):
        if trap == -10:  # _kernelrpc_mach_vm_allocate_trap
            task, pointer, low, high, flags = args[:5]
            return self.vm_allocate(task, pointer, low | high << 32, flags, wide=True)
        if trap == -11:  # _kernelrpc_vm_allocate_trap
            return self.vm_allocate(*args[:4])
        if trap in (-12, -13):  # mach_vm_deallocate / vm_deallocate
            task, address = args[:2]
            if trap == -12:
                address |= args[2] << 32
                length = args[3] | args[4] << 32
            else:
                length = args[2]
            if task != TASK_PORT or address + length > 2**32:
                return 4  # KERN_INVALID_ARGUMENT
            if length:
                self.deallocate_memory(address, length)
            return 0
        if trap == -15:  # _kernelrpc_vm_protect_trap
            task, address, length, maximum, protection = args[:5]
            if task != TASK_PORT or maximum not in (0, 1):
                return 4
            return self.vm_protect(address, length, bool(maximum), protection)
        if trap == -14:  # _kernelrpc_mach_vm_protect_trap
            task, address, address_high, length, length_high, maximum, protection = args
            if task != TASK_PORT or maximum not in (0, 1):
                return 4
            if address_high or length_high:
                return 1
            return self.vm_protect(address, length, bool(maximum), protection)
        if trap == -26:  # mach_reply_port creates a receive right on every call.
            port = self.allocate_receive_right()
            self.log(f'Mach mach_reply_port() -> 0x{port:x}')
            return port
        ports = {
            -27: ('thread_self', self.thread.port),
            -28: ('task_self', TASK_PORT),
            -29: ('host_self', HOST_PORT),
        }
        if trap in ports:
            name, port = ports[trap]
            self.send_rights[port] += 1
            self.log(f'Mach {name}() -> 0x{port:x}')
            return port
        if trap == -3:
            ticks = guest_clock.monotonic_ns()
            self.cpu.reg_write(UC_ARM_REG_R1, ticks >> 32)
            return ticks & 0xFFFFFFFF
        if trap == -16:  # _kernelrpc_mach_port_allocate_trap
            task, right, output = args[:3]
            if task != TASK_PORT or right not in (1, 3):
                return 4
            if right == 1:  # MACH_PORT_RIGHT_RECEIVE
                port = self.allocate_receive_right()
            else:  # MACH_PORT_RIGHT_PORT_SET
                port = self.allocate_port()
                self.port_sets[port] = set()
            self.cpu.mem_write(output, struct.pack('<I', port))
            self.log(f'Mach port_allocate(right={right}) -> 0x{port:x}')
            return 0
        if trap == -17:  # _kernelrpc_mach_port_destroy_trap
            return self.destroy_port(args[1]) if args[0] == TASK_PORT else 4
        if trap == -18:  # _kernelrpc_mach_port_deallocate_trap
            task, port = args[:2]
            self.log(f'Mach port_deallocate(task=0x{task:x}, port=0x{port:x})')
            if task != TASK_PORT:
                return 4
            if self.send_once.pop(port, None) is not None:
                return 0
            for rights in (self.send_rights, self.dead_names):
                if rights[port]:
                    rights[port] -= 1
                    if rights is self.send_rights:
                        self.release_unused_memory_entry(port)
                        self.notify_no_senders(port)
                    return 0
            return 15
        if trap == -19:  # _kernelrpc_mach_port_mod_refs_trap
            task, port, right, raw_delta = args[:4]
            delta, = struct.unpack('<i', struct.pack('<I', raw_delta))
            if task != TASK_PORT:
                return 4
            self.log(f'Mach port_mod_refs(port=0x{port:x}, right={right}, delta={delta})')
            if right in (1, 3) and delta in (0, -1):  # receive right or port set
                table = self.receive_rights if right == 1 else self.port_sets
                if port not in table:
                    return 15
                return self.destroy_port(port, keep_send_refs=right == 1) if delta else 0
            if right in (0, 4):  # send right or dead name
                rights = self.send_rights if right == 0 else self.dead_names
                if not rights[port] or rights[port] + delta < 0:
                    return 15
                rights[port] += delta
                if right == 0:
                    self.release_unused_memory_entry(port)
                    self.notify_no_senders(port)
                return 0
            return 4
        if trap == -20:  # _kernelrpc_mach_port_move_member_trap
            return self.move_port_member(*args[1:3]) if args[0] == TASK_PORT else 4
        if trap == -21:  # _kernelrpc_mach_port_insert_right_trap
            task, name, port, disposition = args[:4]
            if task != TASK_PORT or name != port or port not in self.receive_rights or disposition != 20:
                return 4
            self.send_rights[port] += 1
            self.receive_rights[port].make_send_count += 1
            self.log(f'Mach port_insert_right(make-send, 0x{port:x})')
            return 0
        if trap in (-22, -23):  # _kernelrpc_mach_port_insert/extract_member_trap
            if args[0] != TASK_PORT:
                return 4
            return self.change_port_membership(*args[1:3], insert=trap == -22)
        if trap == -89:
            self.cpu.mem_write(args[0], struct.pack('<2I', 1, 1))
            return 0
        if trap in (-91, -92, -93, -94):
            return self.mach_timer(trap, *args[:3])
        if trap == -31:
            return self.mach_msg(*args[:6])
        if trap in (-44, -45):  # task_name_for_pid / task_for_pid
            task, pid, output = args[:3]
            if task != TASK_PORT or pid != self.pid:
                self.cpu.mem_write(output, bytes(4))
                return 5  # KERN_FAILURE
            port = TASK_NAME_PORT if trap == -44 else TASK_PORT
            self.send_rights[port] += 1
            self.cpu.mem_write(output, struct.pack('<I', port))
            return 0
        if trap == -46:  # pid_for_task
            task, output = args[:2]
            if task not in (TASK_PORT, TASK_NAME_PORT) or not self.send_rights[task]:
                return 5
            self.cpu.mem_write(output, struct.pack('<I', self.pid))
            return 0
        if trap in (-59, -60):  # swtch_pri / swtch
            if self.ready or (self.workqueue and any(self.workqueue.pending)):
                self.thread_switch(0, 0, 0)
                return 1
            return 0
        if trap == -61:
            return self.thread_switch(*args[:3])
        if trap in (-33, -36):
            return self.semaphore_trap(trap, args[0])
        if trap == -32:  # mach_msg_overwrite_trap: a separate receive buffer is not supported
            if args[7] not in (0, args[0]):
                return self.unsupported('mach_msg_overwrite with its own receive buffer', 0x10004008)
            return self.mach_msg(*args[:6])
        if trap == -34:  # semaphore_signal_all
            semaphore = self.semaphores.get(args[0])
            if semaphore is None:
                return 4
            while semaphore.waiters:
                self.resume_semaphore(semaphore.waiters.popleft())
            return 0
        if trap == -35:  # semaphore_signal_thread: a given thread, or any when none is given
            port, thread_port = args[:2]
            semaphore = self.semaphores.get(port)
            if semaphore is None:
                return 4
            if not thread_port:
                return self.semaphore_trap(-33, port)
            waiter = next((thread for thread in semaphore.waiters if thread.port == thread_port), None)
            if waiter is None:
                return 24  # KERN_NOT_WAITING
            semaphore.waiters.remove(waiter)
            self.resume_semaphore(waiter)
            return 0
        if trap in (-37, -39):  # semaphore_wait_signal / semaphore_timedwait_signal: signal, then wait
            wait_port, signal_port = args[:2]
            if wait_port not in self.semaphores or signal_port not in self.semaphores:
                return 4
            self.semaphore_trap(-33, signal_port)
            if trap == -37:
                return self.semaphore_trap(-36, wait_port)
            seconds, nanos = args[2:4]
            if nanos >= 1_000_000_000:
                return KERN_INVALID_VALUE
            deadline = guest_clock.monotonic() + seconds + nanos / 1_000_000_000 if seconds or nanos else None
            return self.semaphore_trap(-38, wait_port, deadline=deadline)
        if trap in (-90, -62):  # mach_wait_until / clock_sleep_trap
            if trap == -90:
                deadline = (args[0] | args[1] << 32) / 1_000_000_000
            else:
                _, kind, seconds, nanos, wakeup = args[:5]
                if nanos >= 1_000_000_000 or kind not in (0, 1):
                    return KERN_INVALID_VALUE
                deadline = seconds + nanos / 1_000_000_000 + (guest_clock.monotonic() if kind == 0 else 0)
                if wakeup:
                    whole = int(deadline)
                    self.cpu.mem_write(wakeup, struct.pack('<2I', whole, int((deadline - whole) * 1_000_000_000)))
            if deadline > guest_clock.monotonic():
                self.thread.switch_deadline = deadline
                self.sleeping.append(self.thread)
                self.thread.yielded = True
                self.cpu.emu_stop()
            return 0
        if trap == -38:  # semaphore_timedwait
            port, seconds, nanos = args[:3]
            if nanos >= 1_000_000_000:
                return KERN_INVALID_VALUE
            if port not in self.semaphores and not self.send_rights[port]:
                known = (port in self.receive_rights or port in self.send_once
                         or port in self.port_sets or self.dead_names[port])
                return 17 if known else 15  # KERN_INVALID_RIGHT or KERN_INVALID_NAME
            deadline = None
            if seconds or nanos:
                deadline = guest_clock.monotonic() + seconds + nanos / 1_000_000_000
            return self.semaphore_trap(trap, port, deadline=deadline)
        return self.unsupported(f'Mach trap {trap}', 5)  # KERN_FAILURE

    def deallocate_memory(self, address, length):
        low = address & -PAGE
        high = (address + length + PAGE - 1) & -PAGE
        for start, (end, state) in tuple(self.purgeable_memory.items()):
            if start < high and low < end:
                del self.purgeable_memory[start]
                if start < low:
                    self.purgeable_memory[start] = low, state
                if end > high:
                    self.purgeable_memory[high] = end, state
        for start, end, _ in list(self.cpu.mem_regions()):
            first = max(low, start)
            last = min(high, end + 1)
            if first < last:
                self.cpu.mem_unmap(first, last - first)
                if first < MAPPING_END and last > MAPPING_START:
                    self.next_mapping = min(self.next_mapping, max(MAPPING_START, first))
                for page in range(first, last, PAGE):
                    self.vm_max_protection.pop(page, None)
        self.shared_vm_ranges = mappings_after_unmap(self.shared_vm_ranges, low, high)
        for backing in tuple(self.remap_backings):
            backing.remove(low, high)
            if not backing.mappings:
                self.remap_backings.remove(backing)
                self.memory_entry_bytes -= backing.length
                backing.close()
        for view in tuple(self.file_views):
            view.remove(low, high)
            if not view.ranges:
                self.close_file_view(view)
        for port, entry in tuple(self.memory_entries.items()):
            entry.remove(low, high)
            self.release_unused_memory_entry(port)

    def vm_regions(self, address, length):
        end = address + length
        regions = []
        for start, high, flags in self.cpu.mem_regions():
            if start <= address <= high:
                boundary = min(high + 1, end)
                regions.append((address, boundary, flags))
                address = boundary
                if address == end:
                    return regions
        return None

    def guest_output_is_writable(self, address, length):
        regions = self.vm_regions(address, length)
        return bool(address and regions and all(flags & UC_PROT_WRITE for _, _, flags in regions))

    def vm_protect(self, address, length, maximum, protection):
        if protection & ~UC_PROT_ALL or address + length > 2**32:
            return 4
        if not length:
            return 0
        low = address & -PAGE
        high = (address + length + PAGE - 1) & -PAGE
        regions = self.vm_regions(low, high - low)
        if regions is None:
            return 1  # KERN_INVALID_ADDRESS
        pages = range(low, high, PAGE)
        if any(protection & ~self.vm_max_protection.get(page, UC_PROT_ALL) for page in pages):
            return 2  # KERN_PROTECTION_FAILURE
        for start, end, current in regions:
            self.cpu.mem_protect(start, end - start, current & protection if maximum else protection)
        if maximum:
            self.vm_max_protection.update(dict.fromkeys(pages, protection))
        return 0

    def remap_guest_vm(self, source, address, length, mask, flags, copy):
        rounded = (length + PAGE - 1) & -PAGE
        end = source + rounded
        if not rounded or source % PAGE or end > 2**32:
            return 1, 0, 0, 0  # KERN_INVALID_ADDRESS
        if rounded > MEMORY_SIZE:
            return 3, 0, 0, 0  # KERN_NO_SPACE
        regions = self.vm_regions(source, rounded)
        if regions is None or len(regions) != 1:
            return 1, 0, 0, 0
        _, _, protection = regions[0]
        maximum = UC_PROT_ALL
        for page in range(source, end, PAGE):
            maximum &= self.vm_max_protection.get(page, UC_PROT_ALL)

        if copy:
            status, address = self.map_guest_vm(address, length, mask, flags, protection, maximum)
            if not status:
                for offset in range(0, rounded, MAX_IO):
                    count = min(rounded - offset, MAX_IO)
                    self.cpu.mem_write(address + offset, bytes(self.cpu.mem_read(source + offset, count)))
            return status, address, protection, maximum

        for backing in self.remap_backings:
            offset = backing.offset_at(source, end)
            if offset is not None:
                status, address = self.map_guest_vm(address, length, mask, flags, protection, maximum,
                                                     shared_pointer=backing.pointer(offset))
                if not status:
                    backing.mappings[address, address + rounded] = offset
                return status, address, protection, maximum

        # Existing file and shared-memory mappings retain their original owner.
        external = (self.shared_vm_ranges,
                    *(view.ranges for view in self.file_views),
                    *(entry.ranges for entry in self.memory_entries.values()),
                    *(backing.mappings for backing in self.remap_backings))
        if any(low < end and source < high for ranges in external for low, high in ranges):
            # The pages belong to a file or a shared object and cannot be given a second owner.
            # The caller gets a copy as it is now. That is what the render server needs when a
            # layer's image is a mapped cache file, the keyboard's for one: it only reads it.
            for view in self.file_views:
                if view.read_descriptor is not None:
                    for low, high in view.ranges:
                        if low < end and source < high:
                            view.refresh(max(low, source), min(high, end))
            return self.remap_guest_vm(source, address, length, mask, flags, 1)
        if rounded > MEMORY_SIZE - self.memory_entry_bytes:
            return 3, 0, 0, 0
        try:
            original = bytes(self.cpu.mem_read(source, rounded))
            backing = RemapBacking(original)
        except (OSError, UcError):
            return 3, 0, 0, 0
        status, address = self.map_guest_vm(address, length, mask, flags, protection, maximum,
                                            shared_pointer=backing.pointer(0))
        if status:
            backing.close()
            return status, 0, 0, 0
        try:
            self.cpu.mem_unmap(source, rounded)
            try:
                self.cpu.mem_map_ptr(source, rounded, protection, backing.pointer(0))
            except UcError:
                self.cpu.mem_map(source, rounded, protection)
                self.cpu.mem_write(source, original)
                raise
        except UcError:
            self.deallocate_memory(address, rounded)
            backing.close()
            return 3, 0, 0, 0
        backing.mappings[source, end] = 0
        backing.mappings[address, address + rounded] = 0
        self.remap_backings.append(backing)
        self.memory_entry_bytes += rounded
        return 0, address, protection, maximum

    def vm_copy(self, source, length, target):
        if not length:
            return 0
        readable = self.vm_regions(source, length)
        writable = self.vm_regions(target, length)
        if readable is None or writable is None:
            return 1
        if not all(flags & UC_PROT_READ for _, _, flags in readable) or not all(
            flags & UC_PROT_WRITE for _, _, flags in writable
        ):
            return 2
        offsets = range(0, length, MAX_IO)
        if source < target < source + length:
            offsets = reversed(offsets)
        for offset in offsets:
            chunk = min(length - offset, MAX_IO)
            self.cpu.mem_write(target + offset, bytes(self.cpu.mem_read(source + offset, chunk)))
        self.log(f'Mach vm_copy(size=0x{length:x})')
        return 0

    def vm_allocate(self, task, pointer, length, flags, *, wide=False):
        flags &= 0x00ffffff  # The upper byte is a Darwin VM allocation tag.
        if task != TASK_PORT or flags & ~0x13:  # VM_FLAGS_ANYWHERE, PURGABLE, NO_CACHE
            return 4
        if length > MEMORY_SIZE:
            return 3
        address_word = struct.Struct('<Q' if wide else '<I')
        try:
            requested, = address_word.unpack(self.cpu.mem_read(pointer, address_word.size))
        except UcError:
            return 1  # KERN_INVALID_ADDRESS
        if not length:
            self.cpu.mem_write(pointer, bytes(address_word.size))
            return 0
        protection = UC_PROT_READ | UC_PROT_WRITE
        try:
            if flags & 1:
                address = self.map_anonymous(length, protection)
                end = address + ((length + PAGE - 1) & -PAGE)
            else:
                address = requested & -PAGE
                end = (requested + length + PAGE - 1) & -PAGE
                if address < PAGE or end > 2**32:
                    return 1
                self.cpu.mem_map(address, end - address, protection)
        except (OSError, UcError):
            return 3  # KERN_NO_SPACE
        self.cpu.mem_write(pointer, address_word.pack(address))
        if flags & 2:
            self.purgeable_memory[address] = end, 0  # VM_PURGABLE_NONVOLATILE
        self.log(f'Mach vm_allocate(size=0x{length:x}) -> 0x{address:x}')
        return 0

    def control_purgeable_memory(self, address, control, state):
        self.log(f'Mach vm_purgable_control(0x{address:x}, op={control}, state=0x{state:x})')
        if control not in (0, 1):
            return 4, 0
        for entry in self.memory_entries.values():
            if entry.purge_state is not None and any(start <= address < end for start, end in entry.ranges):
                old = entry.purge_state
                if control == 0:
                    entry.purge_state = state & 3
                    if entry.purge_state == 2 and old != 2:
                        for start in range(0, entry.length, MAX_IO):
                            end = min(start + MAX_IO, entry.length)
                            entry.buffer[start:end] = bytes(end - start)
                return 0, old
        layout = next(((start, end, old) for start, (end, old) in self.purgeable_memory.items()
                       if start <= address < end), None)
        if layout is None:
            return 4, 0
        start, end, old = layout
        if control == 0:
            state &= 3
            if state == 2 and old != 2:  # VM_PURGABLE_EMPTY
                for offset in range(start, end, MAX_IO):
                    self.cpu.mem_write(offset, bytes(min(MAX_IO, end - offset)))
            self.purgeable_memory[start] = end, state
        return 0, old

    def thread_switch(self, port, option, milliseconds):
        if option not in (0, 1, 2):
            return 4
        if option == 2 and milliseconds:  # SWITCH_OPTION_WAIT
            self.thread.switch_deadline = guest_clock.monotonic() + milliseconds / 1000
            self.sleeping.append(self.thread)
        elif port and self.send_rights[port]:
            target = next((thread for thread in self.ready if thread.port == port), None)
            if target is not None:
                self.ready.remove(target)
                self.ready.appendleft(target)
        self.thread.yielded = True
        self.cpu.emu_stop()
        return 0

    def semaphore_trap(self, trap, port, *, deadline=None):
        semaphore = self.semaphores.get(port)
        if semaphore is None:
            return 4  # KERN_INVALID_ARGUMENT
        if trap in (-36, -38):
            if semaphore.count:
                semaphore.count -= 1
            elif trap == -38 and deadline is None:
                return KERN_OPERATION_TIMED_OUT
            else:
                self.thread.semaphore = port
                semaphore.waiters.append(self.thread)
                if deadline is not None:
                    self.thread.semaphore_deadline = deadline
                    self.thread.semaphore_mach_timeout = trap == -38
                    self.timed_semaphores.append(self.thread)
                name = 'semaphore_timedwait' if trap == -38 else 'semaphore_wait'
                self.log(f'Mach {name}(0x{port:x}) blocked thread {self.thread.tid}')
                self.cpu.emu_stop()
        elif semaphore.waiters:  # semaphore_signal with a queued waiter
            thread = semaphore.waiters.popleft()
            self.resume_semaphore(thread)
            self.log(f'Mach semaphore_signal(0x{port:x}) woke thread {thread.tid}')
        else:
            semaphore.count += 1
        return 0

    def resume_semaphore(self, thread):
        thread.semaphore = 0
        if thread.semaphore_deadline is not None:
            thread.semaphore_deadline = None
            thread.semaphore_mach_timeout = False
            self.timed_semaphores.remove(thread)
        self.ready.append(thread)

    def bsd_semaphore_wait(self, port, signal, timed, relative, sec_low, sec_high, nanos):
        if port not in self.semaphores or (signal and signal not in self.semaphores):
            return errno.EINVAL, True
        deadline = None
        if timed:
            if nanos >= 1_000_000_000 or sec_high >= 0x80000000:
                return errno.EINVAL, True
            now = guest_clock.monotonic()
            timeout = (sec_low | sec_high << 32) + nanos / 1_000_000_000
            deadline = now + (timeout if relative else max(0, timeout - time.time()))
        if signal:
            self.semaphore_trap(-33, signal)
        if deadline is not None and deadline <= now and self.semaphores[port].count == 0:
            return errno.ETIMEDOUT, True
        return self.semaphore_trap(-36, port, deadline=deadline), False

    def mach_timer(self, trap, name, low, high):
        if trap == -91:  # mk_timer_create
            port = self.allocate_receive_right()
            self.mach_timers[port] = None
            self.log(f'Mach mk_timer_create() -> 0x{port:x}')
            return port
        if name not in self.mach_timers:
            return 4 if name in self.receive_rights else 15
        if trap == -92:  # mk_timer_destroy
            return self.destroy_port(name)
        if trap == -93:  # mk_timer_arm
            self.mach_timers[name] = low | high << 32
            return 0
        previous = self.mach_timers[name] or 0
        self.mach_timers[name] = None
        if low:  # mk_timer_cancel's second argument is an optional result pointer.
            try:
                self.cpu.mem_write(low, struct.pack('<Q', previous))
            except UcError:
                return 5  # KERN_FAILURE
        return 0

    def expire_mach_timers(self):
        now = guest_clock.monotonic_ns()
        for name, expires in self.mach_timers.items():
            if expires is None or expires > now:
                continue
            self.mach_timers[name] = None
            port = self.receive_rights[name]
            message = MSG_HEADER.pack(17 << 8, 48, 0, name, 0, 0) + bytes(24)
            # XNU allocates one kernel message buffer per timer port at creation.
            if any(kernel and queued == message for _, queued, kernel in port.messages):
                continue
            self.enqueue_mach_message(port, message, kernel=True)
            self.log(f'Mach mk_timer(0x{name:x}) fired')

    def mach_msg(self, address, options, send_size, receive_size, receive_name, timeout):
        supported = (MACH_SEND | MACH_SEND_TIMEOUT | MACH_SEND_NOTIFY | MACH_RECEIVE | MACH_RECEIVE_LARGE
                     | MACH_RECEIVE_TIMEOUT | 0x0F000000)
        if options & ~supported or not options & (MACH_SEND | MACH_RECEIVE):
            self.log(f'Mach mach_msg unsupported options=0x{options:x}')
            return MACH_SEND_INVALID_DATA if options & MACH_SEND else MACH_RCV_INVALID_DATA
        if options & MACH_SEND:
            if not MSG_HEADER.size <= send_size <= MAX_IO or send_size % 4:
                return MACH_SEND_INVALID_DATA
            try:
                data = bytes(self.cpu.mem_read(address, send_size))
            except UcError:
                return MACH_SEND_INVALID_DATA
            error = self.send_mach_message(data, options)
            if error or self.thread.terminated:
                return error
        if not options & MACH_RECEIVE:
            return 0
        if (options >> 24) not in MACH_TRAILER_SIZES:
            return MACH_RCV_INVALID_TRAILER
        deadline = guest_clock.monotonic() + timeout / 1000 if options & MACH_RECEIVE_TIMEOUT else None
        wait = MachReceive(receive_name, address, receive_size, options, deadline)
        result = self.receive_mach_message(wait, guest_clock.monotonic(), self.thread)
        if result is not None:
            if result:
                self.log(f'Mach mach_msg receive port=0x{receive_name:x} -> 0x{result:x}')
            if self.reached_receive:
                self.cpu.emu_stop()
            return result
        self.thread.mach_receive = wait
        self.mach_waiters.append(self.thread)
        self.log(f'Mach mach_msg(port=0x{receive_name:x}) blocked thread {self.thread.tid}')
        self.cpu.emu_stop()
        return 0

    def send_mach_message(self, data, options):
        bits, _, remote, local, _, message_id = MSG_HEADER.unpack_from(data)
        self.log(f'Mach mach_msg(id={message_id}, remote=0x{remote:x}, local=0x{local:x}, '
                 f'bits=0x{bits:x}, size={len(data)})')
        if self.photos_bridge is not None:
            bridged = self.photos_bridge.send(self, data, options)
            if bridged is not None:
                return bridged
        if message_id == 3600 and remote == self.thread.port:  # thread_terminate of the caller
            if bits != 0x1511 or local not in self.receive_rights or len(data) != MSG_HEADER.size:
                return MACH_SEND_INVALID_DATA
            if not self.send_rights[remote]:
                return MACH_SEND_INVALID_DEST
            self.terminate_thread(0, 0, remote, 0)
            return 0
        if self.workspace is not None:
            payload = data[MSG_HEADER.size:]
            if remote == self.workspace.port and self.send_rights[remote]:
                if bits != 0x80000013 or local or message_id != XPC_CONNECT:
                    return MACH_SEND_INVALID_DATA
                return self.open_xpc_channel(payload, self.workspace.channels)
            if remote in self.workspace.channels:
                if bits != 0x13 or local or message_id != XPC_MESSAGE or not self.send_rights[remote]:
                    return MACH_SEND_INVALID_DATA
                try:
                    self.workspace.request(remote, payload)
                except ValueError as error:
                    self.log(f'BackBoard workspace request refused: {error}')
                    return MACH_SEND_INVALID_DATA
                except BufferError:
                    return MACH_SEND_TIMED_OUT
                return 0
            if remote in self.workspace.handoffs:
                if bits != 18 or local or message_id != XPC_REPLY:
                    return MACH_SEND_INVALID_DATA
                server_receiver = self.send_once.get(remote)
                if server_receiver is None:
                    return MACH_SEND_INVALID_DEST
                status = self.send_local_mach(data, bits, remote, local, message_id, options)
                if status:
                    return status
                self.destroy_port(server_receiver)
                try:
                    self.workspace.finish_handoff(remote, payload)
                except (ValueError, BufferError) as error:
                    self.log(f'BackBoard workspace receiver reply failed: {error}')
                return 0
        if self.wifi is not None and self.wifi.handles(remote) and self.send_rights[remote]:
            return self.wifi.send(remote, bits, local, message_id, data[MSG_HEADER.size:])
        if self.configd is not None and self.configd.handles(remote) and self.send_rights[remote]:
            return self.configd.send(remote, bits, local, message_id, data[MSG_HEADER.size:])
        if self.sc_helper is not None and self.sc_helper.handles(remote) and self.send_rights[remote]:
            return self.sc_helper.send(remote, bits, local, message_id, data[MSG_HEADER.size:])
        if self.web_bookmarks is not None:
            if remote == self.web_bookmarks.port and self.send_rights[remote]:
                if bits != 0x80000013 or local or message_id != XPC_CONNECT:
                    return MACH_SEND_INVALID_DATA
                return self.open_xpc_channel(data[MSG_HEADER.size:], self.web_bookmarks.channels)
            if remote in self.web_bookmarks.channels:
                if not self.send_rights[remote]:
                    return MACH_SEND_INVALID_DEST
                if bits != 0x13 or local or message_id != XPC_MESSAGE:
                    return MACH_SEND_INVALID_DATA
                if self.web_bookmarks.request(remote, data[MSG_HEADER.size:], self.log):
                    return 0
                return MACH_SEND_INVALID_DATA
        if self.photo_privacy is not None:
            if remote == self.photo_privacy.port and self.send_rights[remote]:
                if bits != 0x80000013 or local or message_id != XPC_CONNECT:
                    return MACH_SEND_INVALID_DATA
                return self.open_xpc_channel(data[MSG_HEADER.size:], self.photo_privacy.channels)
            if remote in self.photo_privacy.channels:
                if not self.send_rights[remote]:
                    return MACH_SEND_INVALID_DEST
                if bits != 0x1513 or local not in self.receive_rights or message_id != XPC_MESSAGE:
                    return MACH_SEND_INVALID_DATA
                port = self.receive_rights[local]
                if len(port.messages) >= port.queue_limit:
                    return MACH_SEND_TIMED_OUT
                try:
                    payload = self.photo_privacy.reply(data[MSG_HEADER.size:], self.log)
                except ValueError:
                    return MACH_SEND_INVALID_DATA
                reply = MSG_HEADER.pack(18 << 8, MSG_HEADER.size + len(payload), 0, local, 0, XPC_REPLY) + payload
                self.enqueue_mach_message(port, reply)
                return 0
        if remote == self.install_port and self.send_rights[remote]:
            if self.firmware == IOS6 and bits == 0x80000013 and not local and message_id == XPC_CONNECT:
                return self.open_xpc_channel(data[MSG_HEADER.size:], self.installation.channels)
            if bits != 0x80000013 or local or message_id != INSTALL_MESSAGE:
                return MACH_SEND_INVALID_DATA
            return self.installation_request(data[MSG_HEADER.size:])
        if self.installation is not None and remote in self.installation.channels:
            if not self.send_rights[remote]:
                return MACH_SEND_INVALID_DEST
            if bits != 0x13 or local or message_id != XPC_MESSAGE:
                return MACH_SEND_INVALID_DATA
            return self.installation_xpc_request(remote, data[MSG_HEADER.size:])
        if remote == self.security_port and self.send_rights[remote]:
            if bits != 0x80000013 or message_id != TRUST_REQUEST or local:
                return MACH_SEND_INVALID_DATA
            return self.trust_mach_request(data[MSG_HEADER.size:])
        if remote == self.backboard_check_in_port and self.send_rights[remote]:
            if bits != 0x80000013 or local or message_id != SYSTEM_APP_IS_WAITING:
                return MACH_SEND_INVALID_DATA
            return self.backboard_check_in(data[MSG_HEADER.size:])
        if remote == self.backboard_hid_port:
            if not self.send_rights[remote]:
                return MACH_SEND_INVALID_DEST
            if message_id == BACKBOARD_SET_ACCELEROMETER:
                if bits != 0x80000013 or local:
                    return MACH_SEND_INVALID_DATA
                return self.backboard_accelerometer(data[MSG_HEADER.size:])
            if message_id == BACKBOARD_BRIGHTNESS_SET:
                if bits != 0x13 or local:
                    return MACH_SEND_INVALID_DATA
                return self.backboard_brightness_set(data[MSG_HEADER.size:])
            if message_id not in (BACKBOARD_BRIGHTNESS_GET, BACKBOARD_BRIGHTNESS_TRANSACTION):
                return MACH_SEND_INVALID_DATA
        if remote in self.receive_rights or remote in self.send_once:
            return self.send_local_mach(data, bits, remote, local, message_id, options)

        if remote not in (HOST_PORT, TASK_PORT, TASK_NAME_PORT, BOOTSTRAP_PORT, self.backboard_display_port,
                          self.backboard_hid_port,
                          SYSTEM_CLOCK_PORT, CALENDAR_CLOCK_PORT, IO_MASTER_PORT, NOTIFY_PORT):
            if (remote not in self.threads and remote not in self.io_registry.values()
                    and remote not in self.io_connections and remote not in self.io_iterators):
                return MACH_SEND_INVALID_DEST
        complex_request = ((remote, message_id) in ((BOOTSTRAP_PORT, 403), (TASK_PORT, SEMAPHORE_DESTROY),
                                                   (self.backboard_hid_port, BACKBOARD_BRIGHTNESS_TRANSACTION),
                                                   (TASK_PORT, MACH_PORT_REQUEST_NOTIFICATION), (TASK_PORT, 3812),
                                                   (TASK_PORT, 3814), (TASK_PORT, 3825), (TASK_PORT, 3826),
                                                   (TASK_PORT, 4811), (TASK_PORT, 4813))
                           or (message_id == 2862 and remote in self.io_services)
                           or (message_id == DISPLAY_NOTIFY_PORT and self.is_display_connection(remote))
                           or (remote == IO_MASTER_PORT and message_id == ADD_MATCHING_NOTIFICATION)
                           or (message_id == ADD_INTEREST and remote in (
                               self.io_registry.get(POWER_ROOT), self.io_registry.get(BATTERY_CLASS)))
                           or (remote == NOTIFY_PORT and bits & 0x80000000))
        expected_bits = 0x80001513 if complex_request else 0x1513
        if bits != expected_bits or local not in self.receive_rights:
            return MACH_SEND_INVALID_DATA
        reply = self.mig_reply(remote, local, message_id, data[MSG_HEADER.size:])
        if reply is None:
            return MACH_SEND_INVALID_DATA
        self.enqueue_mach_message(self.receive_rights[local], reply, kernel=True)
        return 0

    def backboard_accelerometer(self, body):
        layout = '<IIIHBB8sI4f'
        if len(body) != struct.calcsize(layout):
            return MACH_SEND_INVALID_DATA
        count, receiver, _, _, disposition, kind, ndr, enabled, *_ = struct.unpack(layout, body)
        if (count != 1 or disposition != 20 or kind or ndr != NDR or enabled not in (0, 1)
                or (receiver and receiver not in self.receive_rights)):
            return MACH_SEND_INVALID_DATA
        # The virtual iPhone has no motion source. Registration completes without events.
        return 0

    def backboard_brightness_set(self, body):
        if len(body) != 16 or body[:8] != NDR:
            return MACH_SEND_INVALID_DATA
        brightness, persistent = struct.unpack_from('<fB', body, 8)
        if persistent not in (0, 1) or not math.isfinite(brightness) or not 0 <= brightness <= 1:
            return MACH_SEND_INVALID_DATA
        try:
            self.filesystem.data_volume.set_brightness(brightness)
        except OSError as error:
            self.log(f'BackBoard brightness save failed: {error}')
            return MACH_SEND_INVALID_DATA
        self.log(f'BackBoard brightness set to {brightness:.3f}')
        return 0

    def send_workspace_message(self, channel, payload, *, with_reply=False):
        receiver = self.workspace.channels[channel]
        port = self.receive_rights.get(receiver)
        if port is None or receiver in self.transferred_receivers:
            raise ValueError('workspace receiver died')
        if len(port.messages) >= port.queue_limit:
            raise BufferError('workspace receiver is full')
        alias = 0
        if with_reply:
            reply_port = self.allocate_receive_right()
            alias = self.allocate_port()
            self.send_once[alias] = reply_port
        bits = 0x1112 if with_reply else 0x1100
        header = MSG_HEADER.pack(bits, MSG_HEADER.size + len(payload), alias, receiver, 0, XPC_MESSAGE)
        self.enqueue_mach_message(port, header + payload)
        return alias

    def backboard_check_in(self, body):
        if len(body) != 16:
            return MACH_SEND_INVALID_DATA
        count, port, _, _, disposition, kind = struct.unpack('<IIIHBB', body)
        if count != 1 or kind or disposition != 20 or port not in self.receive_rights:
            return MACH_SEND_INVALID_DATA
        # BKSSystemAppCheckIn waits for this one-way message on its own receive port.
        ready = MSG_HEADER.pack(17 << 8, MSG_HEADER.size, 0, port, 0, SYSTEM_APP_CAN_START)
        self.enqueue_mach_message(self.receive_rights[port], ready, kernel=False)
        self.log('BackBoard display is ready for SpringBoard')
        return 0

    def trust_mach_request(self, body):
        if len(body) != 48:
            return MACH_SEND_INVALID_DATA
        count, reply_port, _, _, disposition, port_kind = struct.unpack_from('<IIIHBB', body)
        pointer, size, release, copy, _, kind = struct.unpack_from('<II4B', body, 16)
        sequence, operation, length = struct.unpack_from('<III', body, 36)
        if (count != 2 or port_kind != 0 or disposition != 21 or reply_port not in self.receive_rights
            or kind != 1 or release not in (0, 1) or copy not in (0, 1)
            or body[28:36] != NDR or length != size or size > MAX_TRUST_BYTES):
            return MACH_SEND_INVALID_DATA
        if size:
            try:
                data = bytes(self.cpu.mem_read(pointer, size))
            except UcError:
                return MACH_SEND_INVALID_MEMORY
            if release:
                self.deallocate_memory(pointer, size)
        else:
            data = b''
        self.log(f'guest securityd request {operation}, {size} bytes')
        if operation != TRUST_EVALUATE:
            self.send_trust_reply(reply_port, sequence, ERR_SEC_UNIMPLEMENTED, b'')
        elif not self.trust_service.submit(reply_port, sequence, data):
            self.send_trust_reply(reply_port, sequence, ERR_SEC_NOT_AVAILABLE, b'')
        return 0

    def deliver_trust_replies(self):
        if self.trust_service is not None and self.trust_service.pending:
            for result in self.trust_service.collect():
                self.send_trust_reply(*result)

    def send_trust_reply(self, reply_port, sequence, status, data):
        port = self.receive_rights.get(reply_port)
        if port is None:
            return
        pointer = 0
        if data:
            try:
                pointer = self.map_anonymous(len(data), UC_PROT_READ | UC_PROT_WRITE)
                self.cpu.mem_write(pointer, data)
            except (OSError, UcError):
                status, data, pointer = ERR_SEC_NOT_AVAILABLE, b'', 0
        body = (struct.pack('<III4B', 1, pointer, len(data), 1, 1, 0, 1)
                + NDR + struct.pack('<IiI', sequence, status, len(data)))
        header = MSG_HEADER.pack(0x80001200, MSG_HEADER.size + len(body), 0, reply_port, 0, TRUST_REPLY)
        self.enqueue_mach_message(port, header + body, kernel=True)
        self.log(f'guest securityd reply {status}, {len(data)} bytes')

    def open_xpc_channel(self, data, channels):
        if len(data) != 28:
            return MACH_SEND_INVALID_DATA
        (count, server, _, _, server_right, server_kind, receiver, _, _, receiver_right,
         receiver_kind) = struct.unpack('<IIIHBBIIHBB', data)
        if (count != 2 or server_kind or receiver_kind or server_right != 16 or receiver_right != 20
                or server == receiver or not self.send_rights[server]
                or server not in self.receive_rights or receiver not in self.receive_rights
                or server in self.transferred_receivers or receiver in self.transferred_receivers):
            return MACH_SEND_INVALID_DATA
        self.move_port_member(server, 0)
        self.transferred_receivers[server] = receiver
        self.receive_rights[receiver].make_send_count += 1
        channels[server] = receiver
        return 0

    def installation_xpc_request(self, server, data):
        receiver = self.installation.channels[server]
        port = self.receive_rights.get(receiver)
        if port is None:
            return MACH_SEND_INVALID_DEST
        if len(port.messages) >= port.queue_limit:
            return MACH_SEND_TIMED_OUT
        try:
            request = loads_plist15(installation_xpc_data(data))
            if not isinstance(request, dict):
                return MACH_SEND_INVALID_DATA
            response = self.installation.reply(request, self.log, xpc=True)
            encoded = installation_xpc_message(dumps_plist15(response))
        except ValueError:
            return MACH_SEND_INVALID_DATA
        header = MSG_HEADER.pack(17 << 8, MSG_HEADER.size + len(encoded), 0, receiver, 0, XPC_MESSAGE)
        self.enqueue_mach_message(port, header + encoded)
        return 0

    def installation_request(self, data):
        if len(data) != 40:
            return MACH_SEND_INVALID_DATA
        count, address, length, release, copy, _, memory_kind, callback, _, _, disposition, port_kind = (
            struct.unpack_from('<III4BIIHBB', data)
        )
        port = self.receive_rights.get(callback)
        if (count != 2 or memory_kind != 1 or copy != 1 or release not in (0, 1)
                or port_kind or disposition != 17 or port is None or not self.send_rights[callback]
                or data[28:36] != NDR or struct.unpack_from('<I', data, 36)[0] != length
                or not 0 < length <= MAX_IO):
            return MACH_SEND_INVALID_DATA
        if len(port.messages) >= port.queue_limit:
            return MACH_SEND_TIMED_OUT
        try:
            request = plistlib.loads(bytes(self.cpu.mem_read(address, length)))
        except (ValueError, plistlib.InvalidFileException, UcError):
            return MACH_SEND_INVALID_DATA
        if not isinstance(request, dict):
            return MACH_SEND_INVALID_DATA
        try:
            encoded = plistlib.dumps(self.installation.reply(request, self.log), fmt=plistlib.FMT_BINARY)
            reply = self.map_anonymous(len(encoded), UC_PROT_READ | UC_PROT_WRITE)
        except OSError:
            return MACH_SEND_NO_BUFFER
        self.cpu.mem_write(reply, encoded)
        if release:
            self.deallocate_memory(address, length)
        data = struct.pack('<III4BIIHBB', 2, reply, len(encoded), 1, 1, 0, 1, 0, 0, 0, 17, 0)
        data += NDR + struct.pack('<I', len(encoded))
        header = MSG_HEADER.pack(0x80001100, MSG_HEADER.size + len(data), 0, callback, 0, INSTALL_MESSAGE)
        self.enqueue_mach_message(port, header + data, kernel=True)
        return 0

    def send_local_mach(self, data, bits, remote, local, message_id, options):
        complex_body = bits & 0x80000000
        if bits & ~0x8000ffff:
            return MACH_SEND_INVALID_DATA
        destination_type, reply_type = bits & 0xff, (bits >> 8) & 0xff
        if destination_type == 18:  # MACH_MSG_TYPE_MOVE_SEND_ONCE
            destination = self.send_once.get(remote)
            if destination is None:
                return MACH_SEND_INVALID_DEST
            received_type = 18
        elif destination_type in (17, 19) and self.send_rights[remote]:
            destination = remote
            received_type = 17
        else:
            return MACH_SEND_INVALID_DEST
        port = self.receive_rights.get(destination)
        if port is None:
            return MACH_SEND_INVALID_DEST
        if destination_type != 18 and len(port.messages) >= port.queue_limit:
            key = destination, MACH_NOTIFY_SEND_POSSIBLE
            request = self.port_notifications.get(key)
            if options & MACH_SEND_NOTIFY and request is not None:
                self.port_notifications[key] = request[0], 1
            return MACH_SEND_TIMED_OUT
        make_reply = reply_type == 21 and local in self.receive_rights
        # With a null reply name Mach copies no right but still converts the disposition.
        if (local and not make_reply) or reply_type not in (0, 17, 18, 19, 20, 21):
            return MACH_SEND_INVALID_REPLY
        if reply_type in (19, 20):  # COPY_SEND, MAKE_SEND -> PORT_SEND
            reply_type = 17
        elif reply_type == 21:  # MAKE_SEND_ONCE -> PORT_SEND_ONCE
            reply_type = 18
        body = data[MSG_HEADER.size:]
        if complex_body:
            body, error = self.copy_mach_descriptors(body, destination)
            if error:
                return error
        if make_reply:  # MACH_MSG_TYPE_MAKE_SEND_ONCE
            reply_name = self.allocate_port()
            self.send_once[reply_name] = local
        else:
            reply_name = 0
        if destination_type == 18:
            del self.send_once[remote]
        elif destination_type == 17:
            self.send_rights[remote] -= 1
            self.notify_no_senders(remote)
        received_bits = complex_body | (received_type << 8) | reply_type
        header = MSG_HEADER.pack(received_bits, len(data), reply_name, destination, 0, message_id)
        if (message_id == STATUS_BAR_GET_DATA and bits == 0x1513 and not body and self.status_bar is not None
                and destination == self.bootstrap_services.get(STATUS_BAR_SERVICE)
                and self.status_bar.port != destination and len(port.messages) + 1 < port.queue_limit):
            # Seed the native server before its first client reads the initially empty record.
            self.publish_status_bar(destination, port)
        self.enqueue_mach_message(port, header + body)
        return 0

    def refresh_status_bar(self):
        status = self.status_bar
        now = guest_clock.monotonic()
        if status.deadline is None or now < status.deadline:
            return
        name = self.bootstrap_services.get(STATUS_BAR_SERVICE)
        port = self.receive_rights.get(name)
        if name != status.port or port is None:
            status.port = status.deadline = None
        elif len(port.messages) < port.queue_limit:
            self.publish_status_bar(name, port)
        else:
            status.deadline = now + 0.25

    def publish_status_bar(self, name, port):
        now = time.time()
        record = self.status_bar.record(now)
        address = self.map_anonymous(len(record), UC_PROT_READ | UC_PROT_WRITE)
        self.cpu.mem_write(address, record)
        # UIStatusBarServer owns and releases the out-of-line record after receiving it.
        body = struct.pack('<III4B', 1, address, len(record), 1, 1, 0, 1) + NDR + struct.pack('<Ii', len(record), 0)
        header = MSG_HEADER.pack(0x80001100, MSG_HEADER.size + len(body), 0, name, 0, STATUS_BAR_POST_DATA)
        self.enqueue_mach_message(port, header + body)
        self.status_bar.port = name
        self.status_bar.deadline = guest_clock.monotonic() + 60 - now % 60
        self.log('published standalone UIKit status bar data')

    def copy_mach_descriptors(self, body, destination):
        if len(body) < 4:
            return None, MACH_SEND_INVALID_DATA
        count, = struct.unpack_from('<I', body)
        descriptor = struct.Struct('<II4B')
        if count > 64 or 4 + count * descriptor.size > len(body):
            return None, MACH_SEND_INVALID_DATA
        sources = []
        port_rights = []
        moved_receivers = set()
        moved_sends = Counter()
        moved_aliases = set()
        total = 0
        for offset in range(4, 4 + count * descriptor.size, descriptor.size):
            pointer, size, deallocate, copy, _, kind = descriptor.unpack_from(body, offset)
            if kind == 0:  # mach_msg_port_descriptor_t
                name, _, _, disposition, _ = struct.unpack_from('<IIHBB', body, offset)
                if not 16 <= disposition <= 21:
                    return None, MACH_SEND_INVALID_DATA
                if name:
                    if disposition == 16:
                        if name == destination or name not in self.receive_rights or name in moved_receivers:
                            return None, MACH_SEND_INVALID_DATA
                        moved_receivers.add(name)
                    elif disposition in (17, 19):
                        if self.send_rights[name] <= moved_sends[name]:
                            return None, MACH_SEND_INVALID_DATA
                        if disposition == 17:
                            moved_sends[name] += 1
                    elif disposition == 18:
                        if name not in self.send_once or name in moved_aliases:
                            return None, MACH_SEND_INVALID_DATA
                        moved_aliases.add(name)
                    elif name not in self.receive_rights:
                        return None, MACH_SEND_INVALID_DATA
                port_rights.append((offset, name, disposition))
                continue
            if kind not in (1, 3) or deallocate not in (0, 1) or copy not in (0, 1):
                return None, MACH_SEND_INVALID_DATA
            total += size
            if total > MAX_OUT_OF_LINE:
                return None, MACH_SEND_INVALID_MEMORY
            try:
                data = bytes(self.cpu.mem_read(pointer, size)) if size else b''
            except UcError:
                return None, MACH_SEND_INVALID_MEMORY
            sources.append((offset, pointer, data, deallocate, copy, kind))
        received = bytearray(body)
        allocations = []
        start = self.next_mapping
        try:
            for offset, _, data, _, copy, kind in sources:
                target = 0
                if data:
                    target = self.map_anonymous(len(data), UC_PROT_READ | UC_PROT_WRITE)
                    allocations.append((target, len(data)))
                    self.cpu.mem_write(target, data)
                descriptor.pack_into(received, offset, target, len(data), 1, copy, 0, kind)
        except (OSError, UcError):
            for address, length in allocations:
                self.deallocate_memory(address, length)
            self.next_mapping = start
            return None, MACH_SEND_NO_BUFFER
        for _, pointer, data, deallocate, _, _ in sources:
            if deallocate and data:
                self.deallocate_memory(pointer, len(data))
        for offset, name, disposition in port_rights:
            received_type = 17 if disposition in (19, 20) else 18 if disposition == 21 else disposition
            if name:
                if disposition == 16:
                    self.move_port_member(name, 0)
                elif disposition in (19, 20):
                    self.send_rights[name] += 1
                    if disposition == 20:
                        self.receive_rights[name].make_send_count += 1
                elif disposition == 21:
                    receiver = name
                    name = self.allocate_port()
                    self.send_once[name] = receiver
            struct.pack_into('<IIHBB', received, offset, name, 0, 0, received_type, 0)
        if sources:
            self.log(f'Mach copied {len(sources)} out-of-line regions ({total} bytes)')
        return bytes(received), 0

    def enqueue_mach_message(self, port, message, *, kernel=False):
        port.messages.append((self.message_sequence, message, kernel))
        self.message_sequence += 1

    def post_display_tick(self, name, payload):
        port = self.receive_rights.get(name)
        if port is None or name in self.transferred_receivers:
            return False
        if not port.messages:
            self.post_mach_notification(name, IO_NOTIFICATION, payload)
        return True

    def post_mach_notification(self, name, token, payload=b''):
        port = self.receive_rights.get(name)
        if port is None or len(port.messages) >= port.queue_limit:
            return False
        header = MSG_HEADER.pack(17 << 8, MSG_HEADER.size + len(payload), 0, name, 0, token)
        self.enqueue_mach_message(port, header + payload, kernel=True)
        return True

    def post_port_notification(self, recipient, identifier, value):
        port = self.receive_rights.get(recipient)
        if port is not None:
            data = NDR + struct.pack('<I', value)
            message = MSG_HEADER.pack(18 << 8, MSG_HEADER.size + len(data), 0, recipient, 0, identifier) + data
            self.enqueue_mach_message(port, message, kernel=True)

    def request_port_notification(self, name, identifier, sync, recipient, disposition):
        if identifier not in (MACH_NOTIFY_SEND_POSSIBLE, MACH_NOTIFY_PORT_DESTROYED,
                              MACH_NOTIFY_NO_SENDERS, MACH_NOTIFY_DEAD_NAME):
            return 4, 0
        if disposition == 18 and recipient:  # MACH_MSG_TYPE_MOVE_SEND_ONCE
            alias = recipient
            recipient = self.send_once.get(alias)
        elif disposition == 21 or (not recipient and disposition == 18):
            alias = None
        else:
            return 4, 0
        if recipient is None or (recipient and recipient not in self.receive_rights):
            return 17, 0
        port = self.receive_rights.get(name)
        if identifier in (MACH_NOTIFY_PORT_DESTROYED, MACH_NOTIFY_NO_SENDERS) and (
            port is None or name in self.transferred_receivers
        ):
            return 17, 0
        if identifier == MACH_NOTIFY_PORT_DESTROYED and (sync or recipient == name):
            return 4, 0
        if port is None and not self.send_rights[name] and not self.dead_names[name]:
            return 15, 0
        if alias is not None:
            del self.send_once[alias]
        key = name, identifier
        old = self.port_notifications.pop(key, None)
        old_right = 0
        if old is not None:
            old_right = self.allocate_port()
            self.send_once[old_right] = old[0]
        if recipient:
            if sync and self.dead_names[name]:
                self.dead_names[name] += 1
                self.post_port_notification(recipient, MACH_NOTIFY_DEAD_NAME, name)
            elif sync and identifier == MACH_NOTIFY_SEND_POSSIBLE and (
                port is None or len(port.messages) < port.queue_limit
            ):
                self.post_port_notification(recipient, identifier, name)
            else:
                self.port_notifications[key] = (recipient, sync)
                if identifier == MACH_NOTIFY_NO_SENDERS:
                    self.notify_no_senders(name)
        return 0, old_right

    def notify_no_senders(self, name):
        if not self.send_rights[name]:
            self.io_connections.pop(name, None)
            self.io_iterators.pop(name, None)
            self.power.registrations.pop(name, None)
        key = name, MACH_NOTIFY_NO_SENDERS
        request = self.port_notifications.get(key)
        if request is not None and not self.send_rights[name]:
            recipient, sync = request
            count = self.receive_rights[name].make_send_count
            if count >= sync:
                self.post_port_notification(recipient, MACH_NOTIFY_NO_SENDERS, count)
                del self.port_notifications[key]

    def mach_mailbox(self, name):
        if name in self.port_sets:
            members = (self.receive_rights[member] for member in self.port_sets[name])
            return min((port for port in members if port.messages),
                       key=lambda port: port.messages[0][0], default=None)
        return self.receive_rights.get(name) if name not in self.transferred_receivers else None

    def mach_port_event(self, name):
        port = self.mach_mailbox(name)
        if port is None or not port.messages:
            return None
        sequence, message, _ = port.messages[0]
        return sequence, struct.unpack_from('<I', message, 12)[0]

    def receive_mach_event(self, name, address, capacity, options, thread):
        if options >> 24 not in MACH_TRAILER_SIZES:
            return MACH_RCV_INVALID_TRAILER, 0
        port = self.mach_mailbox(name)
        if port is None or not port.messages:
            return MACH_RCV_TIMED_OUT, 0
        size = len(port.messages[0][1])
        now = guest_clock.monotonic()
        wait = MachReceive(name, address, capacity, options, now)
        return self.receive_mach_message(wait, now, thread), size

    def receive_mach_message(self, wait, now, thread):
        if ((wait.port not in self.receive_rights and wait.port not in self.port_sets)
                or wait.port in self.transferred_receivers):
            return MACH_RCV_INVALID_NAME
        port = self.mach_mailbox(wait.port)
        if port is None or not port.messages:
            return MACH_RCV_TIMED_OUT if wait.deadline is not None and now >= wait.deadline else None
        _, message, kernel = port.messages[0]
        trailer_words = MACH_TRAILER_SIZES[wait.options >> 24]
        sender_pid = self.photos_bridge.sender_pid(self, message) if self.photos_bridge is not None else None
        sender = ((0, 1, 0, 0, 0, 0, 0, 0, 0, 0) if kernel else
                  (501, 501, 501, 501, 501, 501, 501, self.pid if sender_pid is None else sender_pid, 0, 0))
        trailer_fields = (port.sequence, *sender, port.context & 0xFFFFFFFF, port.context >> 32, 0, 0)
        trailer = struct.pack(f'<{trailer_words}I', 0, trailer_words * 4, *trailer_fields[:trailer_words - 2])
        try:
            if wait.capacity < len(message) + len(trailer):
                if not wait.options & MACH_RECEIVE_LARGE:
                    self.dequeue_mach_message(port, message)
                    self.finish_port_transfer(message, kernel, discard=True)
                if wait.capacity >= 8:
                    self.cpu.mem_write(wait.address + 4, struct.pack('<I', len(message)))
                return MACH_RCV_TOO_LARGE
            self.cpu.mem_write(wait.address, message + bytes(-len(message) % 4) + trailer)
        except UcError:
            return MACH_RCV_INVALID_DATA
        self.dequeue_mach_message(port, message)
        self.finish_port_transfer(message, kernel)
        message_id, = struct.unpack_from('<i', message, 20)
        self.log(f'Mach received id={message_id} on guest thread {thread.tid} ({thread.name!r})')
        if (message_id, thread.name) == self.stop_on_receive:
            self.reached_receive = True
            print(f'reached Mach receive {message_id} on {thread.name.decode(errors="replace")}')
        return 0

    def dequeue_mach_message(self, port, message):
        port.messages.popleft()
        if self.photos_bridge is not None:
            self.photos_bridge.forget_message(self, message)
        port.sequence += 1
        name, = struct.unpack_from('<I', message, 12)
        key = name, MACH_NOTIFY_SEND_POSSIBLE
        request = self.port_notifications.get(key)
        if request is not None and request[1] and len(port.messages) < port.queue_limit:
            del self.port_notifications[key]
            self.post_port_notification(request[0], MACH_NOTIFY_SEND_POSSIBLE, name)

    def finish_port_transfer(self, message, kernel, *, discard=False):
        if kernel and len(message) == 40 and struct.unpack_from('<i', message, 20)[0] == MACH_NOTIFY_PORT_DESTROYED:
            name, = struct.unpack_from('<I', message, 28)
            if name in self.transferred_receivers:
                del self.transferred_receivers[name]
                if discard:
                    self.destroy_port(name, keep_send_refs=True)

    def wake_mach_waiters(self):
        now = guest_clock.monotonic()
        for thread in tuple(self.mach_waiters):
            result = self.receive_mach_message(thread.mach_receive, now, thread)
            if result is None:
                continue
            if result == MACH_RCV_INVALID_NAME:
                result = MACH_RCV_PORT_DIED
            thread.context.reg_write(UC_ARM_REG_R0, result)
            thread.mach_receive = None
            self.mach_waiters.remove(thread)
            self.ready.append(thread)
            self.log(f'Mach mach_msg resumed thread {thread.tid} -> 0x{result:x}')

    def read_thread_state(self, thread):
        if thread.startup is not None:
            stack, initial = thread.startup
            registers = (*initial, 0) + (0,) * (13 - len(initial) - 1)
            cpsr = 0x30 if thread.entry & 1 else 0x10
            return (*registers, (stack - 16) & -16, 0, thread.entry & ~1, cpsr)
        self.recall_second_core(thread)
        saved = self.cpu if thread is self.thread else thread.context
        return tuple(saved.reg_read(register) for register in ARM_THREAD_STATE)

    @staticmethod
    def mig_string(data, maximum):
        if data[:8] != NDR:
            return None
        field = Emulator.mig_counted_string(data[8:], maximum)
        return field[0] if field is not None else None

    @staticmethod
    def mig_counted_string(data, maximum):
        if len(data) < 9:
            return None
        count, = struct.unpack_from('<I', data, 4)
        if not 1 <= count <= min(len(data) - 8, maximum) or data[7 + count] != 0:
            return None
        return data[8:7 + count], 8 + ((count + 3) & -4)

    @staticmethod
    def io_matching_dictionary(xml):
        try:
            return plistlib.loads(xml, fmt=plistlib.FMT_XML)
        except (ValueError, plistlib.InvalidFileException, ExpatError):
            return None

    def io_battery_matching_notification(self, data):
        if self.power.notification_recipient(data, self.receive_rights) is None or data[16:24] != NDR:
            return None
        notification = self.mig_counted_string(data[24:], 128)
        if notification is None or notification[0] != b'IOServiceFirstMatch':
            return None
        matching_offset = 24 + notification[1]
        matching = self.mig_counted_string(data[matching_offset:], 512)
        if matching is None or not self.power.matches_battery(self.io_matching_dictionary(matching[0])):
            return None
        refs = data[matching_offset + matching[1]:]
        if len(refs) != 16 or struct.unpack_from('<I', refs)[0] != 3:
            return None
        # The stock client drains the initial iterator before waiting for notifications.
        port = self.io_registry_port(BATTERY_CLASS)
        iterator = self.allocate_port()
        self.io_iterators[iterator] = (port, True)
        self.send_rights[iterator] += 1
        self.log(f'IOKit matched {BATTERY_CLASS.decode()} -> 0x{port:x}')
        return struct.pack('<IIIHBB', 1, iterator, 0, 0, 17, 0)

    def io_registry_property_payload(self, xml):
        address = self.map_anonymous(len(xml), UC_PROT_READ | UC_PROT_WRITE)
        self.cpu.mem_write(address, xml)
        return struct.pack('<IIIBBBB', 1, address, len(xml), 1, 0, 0, 1) + NDR + struct.pack('<I', len(xml))

    def mig_reply(self, remote, local, message_id, data):
        reply_bits = 18 << 8  # the reply receive right
        route = (remote, message_id)
        ports = {
            (TASK_PORT, TASK_GET_SPECIAL_PORT): {4: BOOTSTRAP_PORT},
            (HOST_PORT, HOST_GET_CLOCK_SERVICE): {0: SYSTEM_CLOCK_PORT, 1: CALENDAR_CLOCK_PORT},
        }
        if route in ports:
            if len(data) != 12:
                return None
            ndr, selector = struct.unpack('<8sI', data)
            port = ports[route].get(selector)
            if ndr != NDR or port is None:
                payload = NDR + struct.pack('<i', 4)
            else:
                reply_bits |= 0x80000000
                # One inline port descriptor with a transferred send right.
                payload = struct.pack('<IIIHBB', 1, port, 0, 0, 17, 0)
        elif remote == self.backboard_hid_port and message_id == BACKBOARD_BRIGHTNESS_GET:
            if data:
                return None
            payload = NDR + struct.pack('<if', 0, self.filesystem.data_volume.brightness)
        elif remote == self.backboard_hid_port and message_id == BACKBOARD_BRIGHTNESS_TRANSACTION:
            if len(data) != 16:
                return None
            count, port, _, _, disposition, kind = struct.unpack('<IIIHBB', data)
            if count != 1 or disposition != 20 or kind or port not in self.receive_rights:
                return None
            payload = NDR + bytes(4)
        elif route == (HOST_PORT, HOST_GET_IO_MASTER):
            if data:
                return None
            self.send_rights[IO_MASTER_PORT] += 1
            reply_bits |= 0x80000000
            payload = struct.pack('<IIIHBB', 1, IO_MASTER_PORT, 0, 0, 17, 0)
        elif message_id == 1000 and remote in (SYSTEM_CLOCK_PORT, CALENDAR_CLOCK_PORT):  # clock_get_time
            if data:
                return None
            ticks = guest_clock.monotonic_ns() if remote == SYSTEM_CLOCK_PORT else time.time_ns()
            seconds, nanoseconds = divmod(ticks, 1_000_000_000)
            payload = NDR + struct.pack('<3I', 0, seconds & 0xffffffff, nanoseconds)
        elif remote == self.backboard_display_port and message_id in (BACKBOARD_DISPLAY_START, BACKBOARD_MAIN_SCREEN):
            if data or not self.send_rights[remote]:
                return None
            if message_id == BACKBOARD_DISPLAY_START:
                payload = NDR + struct.pack('<2I', 0, 1)
            else:
                # BackBoard passes pixel dimensions and scale to GSSetMainScreenInfo as floats.
                payload = NDR + struct.pack('<I3fI', 0, self.display.width, self.display.height, self.display.scale, 0)
        elif remote == IO_MASTER_PORT and message_id in (2804, 2809, 2873 if self.firmware == IOS6 else 2872):
            matching = self.mig_string(data, 512)
            if matching is None:
                return None
            properties = self.io_matching_dictionary(matching) if message_id != 2809 else None
            if message_id != 2804 or isinstance(properties, dict):
                kind = None
                if message_id == 2809:  # io_registry_entry_from_path
                    self.log(f'IOKit registry path {matching!r}')
                    if matching in DEVICE_TREE or matching in self.io_devices:
                        kind = matching
                else:
                    self.log(f'IOKit matching service {matching!r}')
                    if self.display is not None and self.display.matches(matching):
                        kind = DISPLAY_CLASS
                    elif self.surfaces is not None and self.surfaces.matches(matching):
                        kind = SURFACE_CLASS
                    elif BATTERY_CLASS in self.io_devices and self.power.matches_battery(properties):
                        kind = BATTERY_CLASS
                port = self.io_registry_port(kind)
                if message_id == 2804:
                    iterator = self.allocate_port()
                    self.io_iterators[iterator] = (port, True)
                    port = iterator
                if port:
                    self.send_rights[port] += 1
                reply_bits |= 0x80000000
                payload = struct.pack('<IIIHBB', 1, port, 0, 0, 17, 0)
            else:
                payload = NDR + struct.pack('<I', IO_BAD_ARGUMENT)
        elif route == (IO_MASTER_PORT, ADD_MATCHING_NOTIFICATION) and BATTERY_CLASS in self.io_devices:
            payload = self.io_battery_matching_notification(data)
            if payload is None:
                return None
            reply_bits |= 0x80000000
        elif message_id in (2802, 2803) and remote in self.io_iterators:
            if data:
                return None
            port, pending = self.io_iterators[remote]
            if message_id == 2803:  # io_iterator_reset
                self.io_iterators[remote] = (port, True)
                payload = NDR + struct.pack('<I', 0)
            elif port and pending:  # io_iterator_next
                self.io_iterators[remote] = (port, False)
                self.send_rights[port] += 1
                reply_bits |= 0x80000000
                payload = struct.pack('<IIIHBB', 1, port, 0, 0, 17, 0)
            else:
                payload = NDR + struct.pack('<I', IO_NO_DEVICE)
        elif message_id == 2805 and remote in self.io_registry.values():  # io_registry_entry_get_property
            key = self.mig_string(data, 128)
            if key is None:
                return None
            path = next(path for path, port in self.io_registry.items() if port == remote)
            value = DEVICE_TREE.get(path, {}).get(key)
            self.log(f'IOKit property {key!r} on {path!r}')
            xml = None
            if value is not None:
                xml = b'<data ID="0">' + base64.b64encode(value) + b'</data>\0'
            elif path == DISPLAY_CLASS and key == b'swap_notify_trace':
                xml = b'<integer size="32" ID="0">0x0</integer>\0'
            elif path == BATTERY_CLASS:
                xml = self.power.battery_xml(key)
            if xml is None:
                payload = NDR + struct.pack('<I', 0xe00002f0)  # kIOReturnNotFound
            else:
                reply_bits |= 0x80000000
                payload = self.io_registry_property_payload(xml)
        elif message_id == GET_PROPERTIES and remote == self.io_registry.get(BATTERY_CLASS):
            if data:
                return None
            battery = self.power.battery
            self.log(f'IOKit battery properties: {battery.level}% {battery.state}')
            reply_bits |= 0x80000000
            payload = self.io_registry_property_payload(self.power.battery_xml())
        elif message_id == 2862 and remote in self.io_services:  # io_service_open_extended
            client_type = MobileDisplay.open_type(data, TASK_PORT)
            if client_type is None:
                return None
            client = self.io_services[remote]
            if client_type:
                client = self.surfaces.export_port(client_type) if client is self.surfaces else None
            if client is None:
                payload = NDR + struct.pack('<I', IO_NOT_SUPPORTED)
            else:
                if client_type:
                    self.log(f'IOSurface exported {client_type} as a Mach port')
                connection = self.allocate_port()
                self.io_connections[connection] = client
                self.send_rights[connection] += 1
                self.log(f'IOKit {type(client).__name__} opened -> 0x{connection:x}')
                reply_bits |= 0x80000000
                payload = struct.pack('<IIIHBB', 1, connection, 0, 0, 17, 0) + NDR + bytes(4)
        elif message_id == ADD_INTEREST and remote in (self.io_registry.get(POWER_ROOT),
                                                        self.io_registry.get(BATTERY_CLASS)):
            interest = (b'IOGeneralInterest' if remote == self.io_registry.get(BATTERY_CLASS)
                        else b'IOAppPowerStateInterest')
            registration = self.power.register(data, self.receive_rights, self.mig_string, self.allocate_port, interest)
            if registration is None:
                return None
            self.send_rights[registration] += 1
            self.log(f'IOKit registered {interest.decode()} notifications -> 0x{registration:x}')
            reply_bits |= 0x80000000
            payload = struct.pack('<IIIHBB', 1, registration, 0, 0, 17, 0)
        elif message_id == DISPLAY_NOTIFY_PORT and self.is_display_connection(remote):
            payload = self.display.notification_port(remote, data, lambda name: (
                name in self.receive_rights and name not in self.transferred_receivers))
        elif message_id == 2865 and remote in self.io_connections:
            client = self.io_connections[remote]
            if client is self.power:
                payload = NDR + struct.pack('<I', IO_NOT_SUPPORTED)
            elif client is self.display:
                payload = client.call(data, self.log, connection=remote)
            else:
                payload = client.call(data, self.log)
        elif message_id == 2816 and remote in self.io_connections:  # io_service_close
            if data:
                return None
            if self.io_connections.pop(remote) is self.display:
                self.display.close(remote)
            payload = NDR + bytes(4)
        elif remote == NOTIFY_PORT:
            try:
                payload = self.notifications.request(message_id, data, self.cpu.mem_read, self.receive_rights,
                                                     self.post_mach_notification, self.log)
            except UcError:
                return None
            if payload is None:
                return None
        elif route == (BOOTSTRAP_PORT, 412) and self.device_info is not None:  # vprocmgr_getsocket
            if data:
                return None
            payload = NDR + bytes(4) + LAUNCH_SOCKET.ljust(128, b'\0')
        elif route == (TASK_PORT, 3201):  # mach_port_type
            if len(data) != 12:
                return None
            ndr, name = struct.unpack('<8sI', data)
            receive = name in self.receive_rights and name not in self.transferred_receivers
            rights = (int(bool(self.send_rights[name])) << 16) | (int(receive) << 17)
            rights |= int(name in self.send_once) << 18
            rights |= int(name in self.port_sets) << 19
            rights |= int(bool(self.dead_names[name])) << 20
            self.log(f'MIG mach_port_type(name=0x{name:x}) -> 0x{rights:x}')
            if ndr != NDR:
                payload = NDR + struct.pack('<i', 4)
            elif not rights:
                payload = NDR + struct.pack('<i', 15)
            else:
                payload = NDR + struct.pack('<2I', 0, rights)
        elif route == (TASK_PORT, 3205):  # mach_port_destroy
            if len(data) != 12:
                return None
            ndr, port = struct.unpack('<8sI', data)
            result = self.destroy_port(port) if ndr == NDR else 4
            payload = NDR + struct.pack('<i', result)
        elif route == (TASK_PORT, 3212):  # mach_port_move_member
            if len(data) != 16:
                return None
            ndr, member, group = struct.unpack('<8s2I', data)
            result = self.move_port_member(member, group) if ndr == NDR else 4
            payload = NDR + struct.pack('<i', result)
        elif route == (TASK_PORT, MACH_PORT_REQUEST_NOTIFICATION):
            if len(data) != 36:
                return None
            count, recipient, _, _, disposition, kind, ndr, name, identifier, sync = struct.unpack(
                '<IIIHBB8s3I', data
            )
            if count != 1 or kind or ndr != NDR:
                return None
            result, previous = self.request_port_notification(name, identifier, sync, recipient, disposition)
            self.log(f'MIG mach_port_request_notification(0x{name:x}, id={identifier}, sync={sync}) -> {result}')
            if result:
                payload = NDR + struct.pack('<I', result)
            else:
                reply_bits |= 0x80000000
                payload = struct.pack('<IIIHBB', 1, previous, 0, 0, 18, 0)
        elif route == (TASK_PORT, 3217):  # mach_port_get_attributes
            if len(data) != 20:
                return None
            ndr, name, flavor, capacity = struct.unpack('<8s3I', data)
            port = self.receive_rights.get(name)
            self.log(f'MIG mach_port_get_attributes(name=0x{name:x}, flavor={flavor}, capacity={capacity})')
            if ndr != NDR or flavor != 1 or capacity < 1:
                payload = NDR + struct.pack('<i', 4)
            elif port is None:
                payload = NDR + struct.pack('<i', 15)
            else:
                payload = NDR + struct.pack('<3I', 0, 1, port.queue_limit)
        elif route == (TASK_PORT, 3218):  # mach_port_set_attributes
            if len(data) < 20:
                return None
            ndr, name, flavor, count = struct.unpack_from('<8s3I', data)
            port = self.receive_rights.get(name)
            if len(data) != 20 + count * 4:
                return None
            status = 4  # KERN_INVALID_ARGUMENT
            if ndr == NDR and port is not None and flavor == 1 and count:
                # MACH_PORT_LIMITS_INFO uses the first word even if the client passes more.
                limit, = struct.unpack_from('<I', data, 20)
                if limit <= 1024:
                    port.queue_limit = limit
                    status = 0
            elif ndr == NDR and port is not None and flavor == 4 and not count and self.firmware == IOS6:
                # MACH_PORT_TEMPOWNER concerns priority donation to another task.
                # All receive rights here belong to one emulated task.
                status = 0
            payload = NDR + struct.pack('<i', status)
        elif remote == BOOTSTRAP_PORT and message_id in (402, 403, 404):
            registered_port = None
            disposition = None
            if message_id == 403:
                if len(data) < 16:
                    return None
                descriptors, registered_port, _, _, disposition, kind = struct.unpack_from('<IIIHBB', data)
                if descriptors != 1 or kind != 0 or disposition not in (17, 19, 20):
                    return None
                data = data[16:]
            if len(data) < 136 or data[:8] != NDR:
                return None
            name, terminator, _ = data[8:136].partition(b'\0')
            if not name or not terminator:
                return None
            port = self.bootstrap_services.get(name)
            if message_id == 404 and name == NOTIFY_SERVICE:
                port = NOTIFY_PORT
            self.log(f'MIG bootstrap {message_id} service={name!r}')
            if message_id == 403:
                valid_right = (registered_port in self.receive_rights if disposition == 20
                               else self.send_rights[registered_port] > 0)
                if valid_right and (not port or port == registered_port):
                    self.bootstrap_services[name] = registered_port
                    if disposition == 17:
                        self.send_rights[registered_port] -= 1
                    payload = NDR + struct.pack('<i', 0)
                else:
                    payload = NDR + struct.pack('<i', 1103 if valid_right else 4)
            elif (port is None and not (message_id == 402 and self.owns_service(name))) or (message_id == 404 and not port):
                payload = NDR + struct.pack('<i', 1102)  # BOOTSTRAP_UNKNOWN_SERVICE
            elif message_id == 402 and port:
                payload = NDR + struct.pack('<i', 1103)  # BOOTSTRAP_SERVICE_ACTIVE
            else:
                if message_id == 402:
                    port = self.allocate_receive_right()
                    self.bootstrap_services[name] = port
                    disposition = 16  # MACH_MSG_TYPE_MOVE_RECEIVE
                else:
                    self.send_rights[port] += 1
                    disposition = 17  # MACH_MSG_TYPE_MOVE_SEND
                reply_bits |= 0x80000000
                payload = struct.pack('<IIIHBB', 1, port, 0, 0, disposition, 0)
                if message_id == 402:  # iOS bootstrap_check_in3 also returns an instance UUID.
                    payload += NDR + bytes(16)
        elif remote == TASK_PORT and message_id in (TASK_THREADS, MACH_PORTS_LOOKUP):
            if data:
                return None
            # A direct boot has no inherited launchd XPC or legacy registered ports.
            names = tuple(self.threads) if message_id == TASK_THREADS else (0, 0, 0)
            count = len(names)
            address = self.map_anonymous(count * 4, UC_PROT_READ | UC_PROT_WRITE)
            self.cpu.mem_write(address, struct.pack(f'<{count}I', *names))
            self.send_rights.update(name for name in names if name)
            reply_bits |= 0x80000000
            payload = struct.pack('<IIIBBBB', 1, address, count, 1, 1, 17, 2) + NDR + struct.pack('<I', count)
        elif route == (TASK_PORT, 3800):  # vm_region
            if len(data) != 20:
                return None
            ndr, address, flavor, count = struct.unpack('<8s3I', data)
            if ndr != NDR or flavor not in (9, 10) or count < (9 if flavor == 9 else 8):
                payload = NDR + struct.pack('<I', 4)
            else:
                region = next((item for item in self.cpu.mem_regions() if address <= item[1]), None)
                if region is None:
                    payload = NDR + struct.pack('<I', 3)
                else:
                    low, high, protection = region
                    maximum = self.vm_max_protection.get(low, UC_PROT_ALL)
                    basic = struct.pack('<5I', protection, maximum, 1, 0, 0)
                    basic += struct.pack('<QII' if flavor == 9 else '<III', 0, 0, 0)
                    reply_bits |= 0x80000000
                    payload = (struct.pack('<IIIHBB', 1, 0, 0, 0, 17, 0) + NDR
                               + struct.pack('<3I', low, high - low + 1, len(basic) // 4) + basic)
        elif remote == TASK_PORT and message_id in (3814, 4813):  # vm_remap / mach_vm_remap
            wide = message_id == 4813
            layout = '<IIIHBB8s3QIQ2I' if wide else '<IIIHBB8s7I'
            if len(data) != struct.calcsize(layout):
                return None
            (descriptors, source_task, _, _, disposition, kind, ndr, address, length, mask, flags,
             source, copy, inheritance) = struct.unpack(layout, data)
            if descriptors != 1 or kind or disposition != 19 or ndr != NDR:
                return None
            if source_task != TASK_PORT or copy not in (0, 1) or inheritance not in (0, 1, 2):
                payload = NDR + struct.pack('<I', 4)
            else:
                status, address, protection, maximum = self.remap_guest_vm(source, address, length, mask, flags, copy)
                payload = NDR + struct.pack('<I', status)
                if not status:
                    payload += struct.pack('<Q2I' if wide else '<3I', address, protection, maximum)
        elif route == (TASK_PORT, 3808):  # vm_copy
            if len(data) != 20:
                return None
            ndr, source, length, target = struct.unpack('<8s3I', data)
            status = self.vm_copy(source, length, target) if ndr == NDR else 4
            payload = NDR + struct.pack('<I', status)
        elif route == (TASK_PORT, 3805):  # vm_read
            if len(data) != 16:
                return None
            ndr, source, length = struct.unpack('<8s2I', data)
            status, address = 0, 0
            if ndr != NDR or length > MAX_IO:
                status = 4
            elif length:
                try:
                    address = self.map_anonymous(length, UC_PROT_READ | UC_PROT_WRITE)
                except (OSError, UcError):
                    status = 3
                else:
                    status = self.vm_copy(source, length, address)
                    if status:
                        self.deallocate_memory(address, length)
            if status:
                payload = NDR + struct.pack('<I', status)
            else:
                reply_bits |= 0x80000000
                payload = struct.pack('<III4B', 1, address, length, 1, 1, 0, 1) + NDR + struct.pack('<I', length)
        elif remote == TASK_PORT and message_id in (3812, 3826, 4811):  # vm_map / vm_map_64 / mach_vm_map
            layout = {3812: '<IIIHBB8s9I', 3826: '<IIIHBB8s4IQ4I', 4811: '<IIIHBB8s3QIQ4I'}[message_id]
            if len(data) != struct.calcsize(layout):
                return None
            (count, object_port, _, _, disposition, kind, ndr, address, size, mask, flags,
             offset, copy, protection, maximum, inheritance) = struct.unpack(layout, data)
            if count != 1 or kind or disposition not in (17, 19) or ndr != NDR:
                return None
            if copy not in (0, 1) or inheritance not in (0, 1, 2) or (not object_port and offset):
                status, result = 4, 0
            elif object_port:
                status, result = self.map_guest_memory_entry(object_port, offset, copy, address, size, mask, flags,
                                                             protection, maximum)
            else:
                status, result = self.map_guest_vm(address, size, mask, flags, protection, maximum)
            payload = NDR + struct.pack('<I', status)
            if not status:
                payload += struct.pack('<Q' if message_id == 4811 else '<I', result)
        elif route == (TASK_PORT, 3825):  # mach_make_memory_entry_64
            if len(data) != 44:
                return None
            count, parent, _, _, disposition, kind, ndr, size, offset, permission = struct.unpack('<IIIHBB8sQQI', data)
            if count != 1 or kind or disposition not in (17, 19) or ndr != NDR:
                return None
            status, port, size = self.make_memory_entry(size, offset, permission, parent)
            if status:
                payload = NDR + struct.pack('<I', status)
            else:
                reply_bits |= 0x80000000
                payload = struct.pack('<IIIHBB', 1, port, 0, 0, 17, 0) + NDR + struct.pack('<Q', size)
        elif route == (TASK_PORT, 3830):  # vm_purgable_control
            if len(data) != 20:
                return None
            ndr, address, control, state = struct.unpack('<8s3I', data)
            status, old = self.control_purgeable_memory(address, control, state) if ndr == NDR else (4, 0)
            payload = NDR + (struct.pack('<I', status) if status else struct.pack('<2I', 0, old))
        elif message_id in (3601, 3603) and remote in self.threads:  # act_get_state / thread_get_state
            if len(data) != 16:
                return None
            ndr, flavor, limit = struct.unpack('<8s2I', data)
            if ndr != NDR or flavor != 1 or limit < len(ARM_THREAD_STATE):
                payload = NDR + struct.pack('<i', 4)
            else:
                state = self.read_thread_state(self.threads[remote])
                payload = NDR + struct.pack(f'<2I{len(state)}I', 0, len(state), *state)
        elif route == (TASK_PORT, TASK_GET_EXCEPTION_PORTS):
            if len(data) != 12:
                return None
            # MIG reserves 32 inline port descriptors. No exception handlers
            # are installed, so all descriptors are null and the count is zero.
            reply_bits |= 0x80000000
            descriptor = struct.pack('<IIHBB', 0, 0, 0, 17, 0)
            payload = struct.pack('<I', 32) + descriptor * 32 + NDR + bytes(4)
        elif remote == TASK_PORT and message_id in (3228, 3229):  # mach_port_get/set_context
            setting = message_id == 3229
            wide = (self.device_info or {}).get('BuildVersion') == '10A403'
            context_word = struct.Struct('<Q' if wide else '<I')
            if len(data) != 12 + (context_word.size if setting else 0):
                return None
            name, = struct.unpack_from('<I', data, 8)
            port = self.receive_rights.get(name)
            if data[:8] != NDR or port is None or name in self.transferred_receivers:
                payload = NDR + struct.pack('<i', 4)
            elif setting:
                port.context, = context_word.unpack_from(data, 12)
                payload = NDR + bytes(4)
            else:
                payload = NDR + bytes(4) + context_word.pack(port.context)
        elif route == (TASK_PORT, SEMAPHORE_CREATE):
            if len(data) != 16:
                return None
            ndr, policy, initial = struct.unpack('<8sii', data)
            if ndr != NDR or policy not in (0, 1) or initial < 0:
                payload = NDR + struct.pack('<i', 4)
            else:
                port = self.allocate_port()
                self.semaphores[port] = Semaphore(initial)
                reply_bits |= 0x80000000
                payload = struct.pack('<IIIHBB', 1, port, 0, 0, 17, 0)
        elif route == (TASK_PORT, SEMAPHORE_DESTROY):
            if len(data) != 16:
                return None
            count, port, _, _, disposition, kind = struct.unpack('<IIIHBB', data)
            if count != 1 or kind != 0 or disposition not in (17, 19):
                return None
            semaphore = self.semaphores.pop(port, None)
            if semaphore is None:
                payload = NDR + struct.pack('<I', 4)
            else:
                for waiter in semaphore.waiters:
                    waiter.context.reg_write(UC_ARM_REG_R0, 37)  # KERN_TERMINATED
                    self.resume_semaphore(waiter)
                payload = NDR + struct.pack('<I', 0)
        elif route == (HOST_PORT, HOST_INFO):
            if len(data) != 16:
                return None
            ndr, flavor, limit = struct.unpack('<8s2I', data)
            self.log(f'MIG host_info(flavor={flavor}, count={limit})')
            flavors = {
                1: (1, 1, MEMORY_SIZE, 12, 9, 0, 1, 1, 1, 1, MEMORY_SIZE, 0),
                5: (80, 64, 52, 31, 0, 0, 0, 127),
            }
            if ndr != NDR or flavor not in flavors:
                payload = NDR + struct.pack('<i', 4)  # KERN_INVALID_ARGUMENT
            else:
                data = flavors[flavor]
                data = data[:limit]
                payload = NDR + struct.pack(f'<2I{len(data)}I', 0, len(data), *data)
        else:
            payload = NDR + struct.pack('<i', -303)  # MIG_BAD_ID
            self.log(f'MIG unimplemented request id={message_id}, port=0x{remote:x}')
        size = MSG_HEADER.size + len(payload)
        self.log(f'MIG reply id={message_id + 100}, size={size}')
        return MSG_HEADER.pack(reply_bits, size, 0, local, 0, message_id + 100) + payload

    def is_display_connection(self, name):
        return (self.display is not None and self.display.vsync is not None
                and self.io_connections.get(name) is self.display)


def inspect(image):
    print(f'{image.path} ({"MH_DYLINKER" if image.file_type == MH_DYLINKER else "MH_EXECUTE"})')
    if image.entry is not None:
        print(f'  entry 0x{image.entry:08x}')
    if image.interpreter:
        print(f'  interpreter {image.interpreter}')
    for s in image.segments:
        print(f'  {s.name:<12} 0x{s.address:08x} size=0x{s.size:x} file=0x{s.file_size:x} prot={s.protection}')


class LaunchServicesBootstrap(Emulator):
    # Ask the original lsd to generate the cache from the applications in its guest filesystem.
    reply_port = None
    store = None

    def deliver_host_events(self):
        server = self.bootstrap_services.get(LAUNCH_SERVICES_PORT)
        if self.reply_port is None and server and self.send_rights[server]:
            self.reply_port = self.allocate_receive_right()
            bits = 0x1513  # COPY_SEND | MAKE_SEND_ONCE
            request = MSG_HEADER.pack(bits, MSG_HEADER.size, server, self.reply_port, 0, LAUNCH_SERVICES_GET_STORE)
            if self.send_local_mach(request, bits, server, self.reply_port, LAUNCH_SERVICES_GET_STORE, MACH_SEND):
                raise ValueError('original lsd refused the store request')
        if self.reply_port is not None and (messages := self.receive_rights[self.reply_port].messages):
            _, reply, _ = messages.popleft()
            if len(reply) != 1336:
                raise ValueError('invalid original lsd store reply')
            bits, length, _, receiver, _, message_id = MSG_HEADER.unpack_from(reply)
            if (bits, length, receiver, message_id) != (0x80001200, len(reply), self.reply_port,
                                                        LAUNCH_SERVICES_GET_STORE + 100):
                raise ValueError('invalid original lsd store header')
            body = reply[MSG_HEADER.size:]
            count, address, size, _, _, _, kind = struct.unpack_from('<III4B', body)
            name = body[280:1304].split(b'\0', 1)[0]
            reported_size, _ = struct.unpack_from('<II', body, 1304)
            if (count != 1 or kind != 1 or name != os.fsencode(LAUNCH_SERVICES_STORE)
                    or not 4 <= size <= MAX_IO or size != reported_size):
                raise ValueError('invalid original lsd store descriptor')
            self.store = bytes(self.cpu.mem_read(address, size))
            if self.store[:4] != b'\xd0\xfa\xd0\xda':
                raise ValueError('invalid original LaunchServices store')
            self.reached_receive = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('image', type=Path)
    parser.add_argument('--dyld', type=Path, help='local ARMv7 image for LC_LOAD_DYLINKER')
    parser.add_argument('--root', type=Path, help='read-only guest filesystem with the ARMv7 shared cache')
    parser.add_argument('--argv0', help='path the guest sees in the process startup stack')
    parser.add_argument('--inspect', action='store_true', help='print the Mach-O layout and stop')
    parser.add_argument('--trace', action='store_true')
    parser.add_argument('--network', action='store_true', help='enable guest TCP/UDP networking through the host')
    parser.add_argument('--experimental-configd', action='store_true',
                        help='try the unfinished iOS 6 network dynamic store')
    parser.add_argument('--host-gles', '--host-gles1', dest='host_gles1', action='store_true',
                        help='translate supported iOS 6 OpenGL ES calls through macOS CGL')
    parser.add_argument('--host-openal', action='store_true', help='play supported iOS 6 OpenAL effects through macOS')
    parser.add_argument('--host-audioqueue', action='store_true', help='play supported iOS 6 AudioQueue buffers through macOS')
    parser.add_argument('--trust-anchor', type=Path, action='append', default=[],
                        help='add a PEM/DER CA for this guest process only')
    parser.add_argument('--frame', type=Path, help='write the latest full-size submitted display frame as a PNG')
    parser.add_argument('--input-stdin', action='store_true', help='read host button and pointer events from standard input')
    parser.add_argument('--configured', action='store_true', help='start with a configured virtual device profile')
    add_battery_arguments(parser)
    parser.add_argument('--launch-control-fd', type=int, help=argparse.SUPPRESS)
    parser.add_argument('--workspace-frame-directory', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--wallpaper-directory', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--installed-app', type=Path, action='append', default=[], metavar='BUNDLE',
                        help='expose a prepared .app bundle to the guest installation service')
    stop = parser.add_mutually_exclusive_group()
    stop.add_argument('--stop-at-entry', action='store_true', help='stop successfully at the main executable entry')
    stop.add_argument('--stop-on-receive', nargs=2, metavar=('MSG_ID', 'THREAD_NAME'),
                      help='stop successfully when the specified guest thread receives a Mach message')
    stop.add_argument('--stop-on-frame', action='store_true', help='stop when a nonblack frame is written')
    stop.add_argument('--stop-on-notify', type=os.fsencode, metavar='NAME', help='stop when the guest posts NAME')
    parser.add_argument('--limit', type=int, default=2_000_000, help='guest instruction limit per execution slice')
    parser.add_argument('--timeout', type=float, default=5, help='maximum guest run time in seconds')
    args = parser.parse_args()
    if args.limit < 1:
        parser.error('--limit must be positive')
    if args.stop_on_frame and args.frame is None:
        parser.error('--stop-on-frame requires --frame')
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error('--timeout must be finite and positive')
    if args.trust_anchor and not args.network:
        parser.error('--trust-anchor requires --network')
    if args.experimental_configd and not args.network:
        parser.error('--experimental-configd requires --network')
    if args.workspace_frame_directory is not None and args.launch_control_fd is None:
        parser.error('--workspace-frame-directory requires desktop launch control')
    if args.wallpaper_directory is not None and args.root is None:
        parser.error('--wallpaper-directory requires a mounted firmware root')
    try:
        trust_anchors = tuple(cert for path in args.trust_anchor for cert in read_trust_anchor(path))
        image = read_image(args.image)
        if args.inspect:
            inspect(image)
            return 0
        if image.file_type != MH_EXECUTE:
            raise ValueError('the main image must be an MH_EXECUTE')
        dyld = read_image(args.dyld) if args.dyld else None
        if bool(image.interpreter) != bool(dyld):
            raise ValueError(f'interpreter expected: {image.interpreter or "none"} (use --dyld for a dynamic image)')
        if dyld and dyld.file_type != MH_DYLINKER:
            raise ValueError('--dyld requires an MH_DYLINKER image')
        stop_on_receive = None
        if args.stop_on_receive:
            message_id, thread_name = args.stop_on_receive
            stop_on_receive = int(message_id, 0), thread_name.encode()
        options = dict(root=args.root, trace=args.trace, stop_at_entry=args.stop_at_entry,
                       stop_on_receive=stop_on_receive, frame_path=args.frame, stop_on_frame=args.stop_on_frame,
                       stop_on_notify=args.stop_on_notify, input_fd=sys.stdin.fileno() if args.input_stdin else None,
                       configured=args.configured, timeout=args.timeout, network=args.network,
                       experimental_configd=args.experimental_configd,
                       trust_anchors=trust_anchors, host_gles1=args.host_gles1, host_openal=args.host_openal,
                       host_audioqueue=args.host_audioqueue,
                       battery=Battery(args.battery_level, args.battery_state, args.battery_percentage))
        if args.wallpaper_directory is not None:
            options['wallpaper_directory'] = args.wallpaper_directory
        if args.installed_app:
            from guest_app_bundle import inspect_app

            if args.root is None:
                raise ValueError('--installed-app requires a mounted firmware root')
            profile = read_firmware_profile(args.root / SYSTEM_VERSION.lstrip('/'))
            options['installed_apps'] = tuple(inspect_app(path, ios_version=profile.version)
                                               for path in args.installed_app)
        argv = [args.argv0 or str(args.image)]
        if args.launch_control_fd is None:
            return Emulator(**options).run(image, dyld, argv, args.limit)

        with socket.socket(fileno=args.launch_control_fd) as control:
            control.settimeout(3)

            def launch_job(label, program, memory):
                settings = (label.startswith('UIKitApplication:com.apple.Preferences[')
                            and program == '/Applications/Preferences.app/Preferences')
                if not settings and (runner.installation is None or not runner.installation.may_launch(label, program)):
                    return 0
                try:
                    capabilities = memory.snapshot(CAPABILITIES)
                    message = json.dumps({'label': label, 'program': program, 'capabilities': capabilities.hex()})
                    if len(message) >= 8192:
                        return 0
                    control.sendall(message.encode() + b'\n')
                    result = bytearray()
                    while len(result) <= 8 and not result.endswith(b'\n'):
                        part = control.recv(8)
                        if not part:
                            return 0
                        result.extend(part)
                    return int(result) if result.endswith(b'\n') else 0
                except (OSError, ValueError):
                    return 0

            runner = Emulator(**options, launch_job=launch_job, workspace_frame_directory=args.workspace_frame_directory)
            return runner.run(image, dyld, argv, args.limit)
    except (ValueError, OSError, UcError) as exc:
        print(f'emu: {exc}', file=sys.stderr)
        return 125


if __name__ == '__main__':
    sys.exit(main())
