"""Play iOS 6 AudioQueue buffers using macOS and the original guest CF run loop."""

import ctypes as ct
import math
import socket
import struct
from collections import deque
from dataclasses import dataclass, field
from queue import Empty, SimpleQueue
from threading import Lock

from unicorn import UC_HOOK_CODE, UC_PROT_EXEC, UC_PROT_READ, UC_PROT_WRITE, UcError
from unicorn.arm_const import (
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
    UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP,
)

from macho import PAGE


ARM_ARGS = (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)
P, I, U, F, B = ct.c_void_p, ct.c_int32, ct.c_uint32, ct.c_float, ct.c_ubyte
BUFFER_CALLBACK = ct.CFUNCTYPE(None, P, P, P)
PROPERTY_CALLBACK = ct.CFUNCTYPE(None, P, P, U)
AUDIO_EVENT = 0x41514342
INVALID = -50
INVALID_PROPERTY = -66684
MAX_QUEUES = 4
MAX_BUFFERS = 12
MAX_BUFFER_SIZE = 1024 * 1024
MAX_PACKET_DESCRIPTIONS = 8192
DEFERRED = object()
MP3, PCM = 0x2e6d7033, 0x6c70636d
AVAILABLE, QUEUED, CALLBACK_PENDING = range(3)
ASBD = struct.Struct('<d8I')
ARM_BUFFER = struct.Struct('<7I')
PACKET_DESCRIPTION = struct.Struct('<qII')
AUDIO_TIMESTAMP_SIZE = 64
MODE_SOURCE_OFFSET = 140
SETUP_RETURN_OFFSET = MODE_SOURCE_OFFSET + 4

# Install CFMachPort's original source in the run loop and mode passed by the app.
# Preserve r4-r8 and use the literal table for the original 10A403 guest functions.
ARM_RUN_LOOP_SETUP = (
    0xe92d41f0, 0xe1a04000, 0xe1a05001, 0xe3a00000,
    0xe59f1060, 0xe3a03000, 0xe59fc05c, 0xe12fff3c,  # CFMachPortCreate
    0xe1a07000, 0xe3570000, 0x0a000010, 0xe59fc04c,
    0xe12fff3c, 0xe1a08000, 0xe3a00000, 0xe1a01007,  # CFMachPortGetPort
    0xe3a02000, 0xe59fc038, 0xe12fff3c, 0xe3500000,  # CFMachPortCreateRunLoopSource
    0x0a000006, 0xe1a01000, 0xe1a00004, 0xe1a02005,
    0xe59fc020, 0xe12fff3c, 0xe1a00008, 0xe8bd81f0,  # CFRunLoopAddSource
    0xe3a00000, 0xe8bd81f0,                          # Return zero on creation failure.
)


class HostBuffer(ct.Structure):
    _fields_ = [
        ('capacity', U), ('data', P), ('size', U), ('user', P),
        ('packet_capacity', U), ('packet_descriptions', P), ('packet_count', U),
    ]


@dataclass
class Buffer:
    host: int
    capacity: int
    state: int = AVAILABLE

    @property
    def mapping_size(self):
        return (32 + self.capacity + PAGE - 1) & -PAGE


@dataclass
class OutputQueue:
    host: int
    callback: int
    user: int
    port: int
    frame_size: int
    buffers: dict = field(default_factory=dict)
    listeners: dict = field(default_factory=dict)
    generation: int = 0
    submitted: int = 0


@dataclass(frozen=True)
class Callback:
    token: int
    generation: int
    procedure: int
    user: int
    argument: int
    property_change: bool = False


class GuestAudioQueue:
    def __init__(self, runtime):
        self.runtime = runtime
        self.cpu = runtime.cpu
        self.audio = ct.CDLL('/System/Library/Frameworks/AudioToolbox.framework/AudioToolbox')
        self.queues = {}
        self.notices = SimpleQueue()
        self.notice_lock = Lock()
        self.property_notices = set()
        self.property_callbacks = set()
        self.backlog = deque()
        self.events = {}
        self.pending = {}
        self.bridges = {}
        self.identifier = 0
        self.stub = 0
        self.reader, self.writer = socket.socketpair()
        self.reader.setblocking(False)
        self.writer.setblocking(False)
        self.audio_callback = BUFFER_CALLBACK(self.notify_buffer)
        self.property_callback = PROPERTY_CALLBACK(self.notify_property)
        self.install_hooks()

    @property
    def active(self):
        return bool(self.queues)

    def fileno(self):
        return self.reader.fileno()

    def install_hooks(self):
        operations = (
            (0x376cfa84, 'NewOutput', (P, BUFFER_CALLBACK, P, P, P, U, ct.POINTER(P)), self.new_output),
            (0x376d7218, 'AllocateBuffer', (P, U, ct.POINTER(P)), self.allocate),
            (0x376da878, 'EnqueueBuffer', (P, P, U, P), self.enqueue),
            (0x3772d33c, 'FreeBuffer', (P, P), self.free),
            (0x3772cea0, 'Dispose', (P, B), self.dispose),
            (0x376de24c, 'Start', (P, P), self.start),
            (0x376de598, 'Stop', (P, B), self.stop),
            (0x3772d668, 'Prime', (P, U, ct.POINTER(U)), self.prime),
            (0x376ddf98, 'SetParameter', (P, U, F), self.set_parameter),
            (0x376dc9b0, 'SetProperty', (P, U, P, U), self.set_property),
            (0x376d9a08, 'GetProperty', (P, U, P, ct.POINTER(U)), self.get_property),
            (0x376d0840, 'AddPropertyListener', (P, U, PROPERTY_CALLBACK, P), self.add_listener),
            (0x3772de08, 'RemovePropertyListener', (P, U, PROPERTY_CALLBACK, P), self.remove_listener),
            (0x376df75c, 'GetCurrentTime', (P, P, P, P), self.get_time),
        )
        for address, name, arguments, handler in operations:
            function = getattr(self.audio, 'AudioQueue' + name)
            function.argtypes, function.restype = arguments, I
            self.hook(address, len(arguments), handler)

    def hook(self, address, count, handler):
        def call(cpu, address, size, data):
            try:
                words = [cpu.reg_read(register) for register in ARM_ARGS[:count]]
                if count > len(ARM_ARGS):
                    extra = count - len(ARM_ARGS)
                    stack = cpu.reg_read(UC_ARM_REG_SP)
                    words.extend(struct.unpack(f'<{extra}I', cpu.mem_read(stack, extra * 4)))
                status = handler(*words)
            except (KeyError, OSError, UcError):
                status = INVALID
            if status is not DEFERRED:
                cpu.reg_write(UC_ARM_REG_R0, status & 0xffffffff)
                cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))

        self.cpu.hook_add(UC_HOOK_CODE, call, begin=address, end=address)

    def next_identifier(self):
        self.identifier += 1
        return self.identifier + 0xa000

    def require_output(self, address, size):
        end = address + size
        for start, last, protection in self.cpu.mem_regions():
            if start <= address <= last and protection & UC_PROT_WRITE:
                address = min(end, last + 1)
                if address == end:
                    return
        raise OSError('AudioQueue output is outside writable guest memory')

    def setup_run_loop(self, runloop, mode):
        if not self.stub:
            stub = self.runtime.map_anonymous(2 * PAGE, UC_PROT_READ | UC_PROT_WRITE)
            dispatch = stub + MODE_SOURCE_OFFSET
            finish = stub + SETUP_RETURN_OFFSET
            try:
                words = (*ARM_RUN_LOOP_SETUP, dispatch, 0x321cc55d, 0x3219f105, 0x321cc7a9,
                         0x321cc30d, 0xe12fff1e, 0xe12fff1e)
                self.cpu.mem_write(stub, struct.pack(f'<{len(words)}I', *words))
                self.cpu.mem_protect(stub, PAGE, UC_PROT_READ | UC_PROT_EXEC)
                self.cpu.mem_protect(stub + PAGE, PAGE, UC_PROT_READ)
            except UcError:
                self.cpu.mem_unmap(stub, 2 * PAGE)
                raise
            self.cpu.hook_add(UC_HOOK_CODE, self.dispatch, begin=dispatch, end=dispatch)
            self.cpu.hook_add(UC_HOOK_CODE, self.finish_setup, begin=finish, end=finish)
            self.stub, self.context, self.finish = stub, stub + PAGE, finish
        for register, value in zip(ARM_ARGS, (runloop, mode, self.context)):
            self.cpu.reg_write(register, value)
        self.cpu.reg_write(UC_ARM_REG_LR, self.finish)
        self.cpu.reg_write(UC_ARM_REG_PC, self.stub)

    def finish_setup(self, cpu, address, size, data):
        request = self.pending.pop(self.runtime.thread.tid, None)
        if request is None:
            return
        token, output, resume, bridge = request
        port = cpu.reg_read(UC_ARM_REG_R0)
        status = INVALID
        if port in self.runtime.receive_rights:
            try:
                self.require_output(output, 4)
                cpu.mem_write(output, struct.pack('<I', token))
                self.bridges[bridge] = port
                self.queues[token].port = port
                self.runtime.log(f'guest AudioQueue attached the original CF run loop on Mach port 0x{port:x}')
                status = 0
            except (OSError, UcError):
                pass
        if status:
            self.dispose(token, 1)
        cpu.reg_write(UC_ARM_REG_R0, status & 0xffffffff)
        cpu.reg_write(UC_ARM_REG_LR, resume)
        cpu.reg_write(UC_ARM_REG_PC, resume)

    def new_output(self, description, callback, user, runloop, mode, flags, output):
        bridge = (runloop, mode)
        if (not callback or not runloop or not mode or flags or len(self.queues) >= MAX_QUEUES
                or (bridge not in self.bridges and len(self.bridges) >= MAX_QUEUES)):
            return INVALID
        stream = bytes(self.cpu.mem_read(description, ASBD.size))
        rate, encoding, format_flags, packet_size, frames, frame_size, channels, bits, reserved = ASBD.unpack(stream)
        if not 8000 <= rate <= 96000 or not 1 <= channels <= 2 or reserved:
            return INVALID
        if encoding == PCM:
            if (frames != 1 or packet_size != frame_size or frame_size % channels
                    or not 1 <= frame_size // channels <= 4
                    or not 1 <= bits <= 8 * frame_size // channels or format_flags & ~0x1f
                    or (format_flags & 1 and (bits != 32 or format_flags & 4))):
                return INVALID
        elif (encoding != MP3 or format_flags or packet_size or frame_size or bits
              or frames not in (0, 576, 1152)):
            return INVALID
        self.require_output(output, 4)
        self.cpu.mem_read(runloop, 4)
        self.cpu.mem_read(mode, 4)
        token, host = self.next_identifier(), P()
        status = self.audio.AudioQueueNewOutput(stream, self.audio_callback, token, None, None, 0, ct.byref(host))
        if status:
            return status
        port = self.bridges.get(bridge, 0)
        if port not in self.runtime.receive_rights:
            self.bridges.pop(bridge, None)
            port = 0
        self.queues[token] = OutputQueue(host.value, callback, user, port, frame_size)
        self.runtime.log(f'opened guest AudioQueue format {encoding.to_bytes(4, "big")!r} at {rate:g} Hz')
        if port:
            try:
                self.cpu.mem_write(output, struct.pack('<I', token))
            except UcError:
                self.dispose(token, 1)
                raise
            return 0
        self.pending[self.runtime.thread.tid] = (token, output, self.cpu.reg_read(UC_ARM_REG_LR), bridge)
        try:
            self.setup_run_loop(runloop, mode)
        except (OSError, UcError):
            del self.pending[self.runtime.thread.tid]
            self.dispose(token, 1)
            raise
        return DEFERRED

    def allocate(self, token, capacity, output):
        queue = self.queues[token]
        if not 0 < capacity <= MAX_BUFFER_SIZE or len(queue.buffers) >= MAX_BUFFERS:
            return INVALID
        self.require_output(output, 4)
        host = P()
        status = self.audio.AudioQueueAllocateBuffer(queue.host, capacity, ct.byref(host))
        if status:
            return status
        buffer = Buffer(host.value, capacity)
        base = None
        try:
            base = self.runtime.map_anonymous(buffer.mapping_size, UC_PROT_READ | UC_PROT_WRITE)
            self.cpu.mem_write(base, ARM_BUFFER.pack(capacity, base + 32, 0, 0, 0, 0, 0))
            self.cpu.mem_write(output, struct.pack('<I', base))
        except (OSError, UcError):
            if base is not None:
                self.cpu.mem_unmap(base, buffer.mapping_size)
            self.audio.AudioQueueFreeBuffer(queue.host, host)
            raise
        queue.buffers[base] = buffer
        return 0

    def enqueue(self, token, address, count, descriptions):
        queue = self.queues[token]
        buffer = queue.buffers[address]
        _, data, size, *_ = ARM_BUFFER.unpack(self.cpu.mem_read(address, ARM_BUFFER.size))
        if (data != address + 32 or not 0 < size <= buffer.capacity
                or count > MAX_PACKET_DESCRIPTIONS or buffer.state != AVAILABLE):
            return INVALID
        if (queue.frame_size and (count or size % queue.frame_size)) or (not queue.frame_size and not count):
            return INVALID
        packet_data = None
        if count:
            packet_data = bytes(self.cpu.mem_read(descriptions, count * PACKET_DESCRIPTION.size))
            end = 0
            for offset, frames, length in PACKET_DESCRIPTION.iter_unpack(packet_data):
                if offset < end or not length or offset + length > size or frames > 1152:
                    return INVALID
                end = offset + length
        native = ct.cast(buffer.host, ct.POINTER(HostBuffer)).contents
        ct.memmove(native.data, bytes(self.cpu.mem_read(data, size)), size)
        native.size = size
        status = self.audio.AudioQueueEnqueueBuffer(queue.host, buffer.host, count, packet_data)
        if not status:
            buffer.state = QUEUED
            queue.submitted += 1
            self.runtime.log(f'guest AudioQueue queued buffer {queue.submitted}, {size} bytes and {count} packets')
        return status

    def free(self, token, address):
        queue = self.queues[token]
        buffer = queue.buffers[address]
        if buffer.state != AVAILABLE:
            return INVALID
        status = self.audio.AudioQueueFreeBuffer(queue.host, buffer.host)
        if not status:
            del queue.buffers[address]
            self.unmap_buffer(address, buffer)
        return status

    def unmap_buffer(self, address, buffer):
        try:
            header = struct.unpack('<II', self.cpu.mem_read(address, 8))
            if header == (buffer.capacity, address + 32):
                self.cpu.mem_unmap(address, buffer.mapping_size)
        except UcError:
            pass  # A guest can already have removed its buffer mapping.

    def dispose(self, token, immediate):
        if immediate != 1:
            return INVALID
        queue = self.queues[token]
        status = self.audio.AudioQueueDispose(queue.host, 1)
        if not status:
            del self.queues[token]
            for address, buffer in queue.buffers.items():
                self.unmap_buffer(address, buffer)
            self.events = {identifier: event for identifier, event in self.events.items() if event.token != token}
            self.backlog = deque(event for event in self.backlog if event.token != token)
            self.property_callbacks = {event for event in self.property_callbacks if event.token != token}
        return status

    def start(self, token, timestamp):
        if timestamp:
            return INVALID
        status = self.audio.AudioQueueStart(self.queues[token].host, None)
        if not status:
            self.runtime.log('guest AudioQueue started through the macOS output device')
        return status

    def stop(self, token, immediate):
        if immediate not in (0, 1):
            return INVALID
        queue = self.queues[token]
        status = self.audio.AudioQueueStop(queue.host, immediate)
        if immediate and not status:
            queue.generation += 1
            self.events = {identifier: event for identifier, event in self.events.items()
                           if event.token != token or event.property_change}
            self.backlog = deque(event for event in self.backlog if event.token != token or event.property_change)
            for buffer in queue.buffers.values():
                buffer.state = AVAILABLE
        return status

    def prime(self, token, frames, output):
        if frames > MAX_BUFFER_SIZE * MAX_BUFFERS:
            return INVALID
        if output:
            self.require_output(output, 4)
        prepared = U()
        status = self.audio.AudioQueuePrime(self.queues[token].host, frames, ct.byref(prepared))
        if not status and output:
            self.cpu.mem_write(output, struct.pack('<I', prepared.value))
        return status

    def set_parameter(self, token, key, raw):
        value, = struct.unpack('<f', struct.pack('<I', raw))
        if key != 1 or not math.isfinite(value) or not 0 <= value <= 1:
            return INVALID
        return self.audio.AudioQueueSetParameter(self.queues[token].host, key, value)

    def set_property(self, token, key, data, size):
        if key != 0x61716d63 or size > 1024:  # 'aqmc', the codec's magic cookie.
            return INVALID_PROPERTY
        cookie = bytes(self.cpu.mem_read(data, size))
        return self.audio.AudioQueueSetProperty(self.queues[token].host, key, cookie, size)

    def get_property(self, token, key, output, capacity):
        length = U(struct.unpack('<I', self.cpu.mem_read(capacity, 4))[0])
        if key not in (0x6171726e, 0x61716674, 0x786f7073) or not 0 < length.value <= ASBD.size:
            return INVALID_PROPERTY
        self.require_output(capacity, 4)
        self.require_output(output, length.value)
        result = ct.create_string_buffer(length.value)
        status = self.audio.AudioQueueGetProperty(self.queues[token].host, key, result, ct.byref(length))
        if not status:
            self.cpu.mem_write(output, result.raw[:length.value])
            self.cpu.mem_write(capacity, struct.pack('<I', length.value))
        return status

    def add_listener(self, token, key, callback, user):
        queue = self.queues[token]
        if key != 0x6171726e or not callback or len(queue.listeners) >= 8:  # AudioQueueProperty_IsRunning.
            return INVALID_PROPERTY
        if not queue.listeners:
            status = self.audio.AudioQueueAddPropertyListener(queue.host, key, self.property_callback, token)
            if status:
                return status
        queue.listeners[(callback, user)] = None
        return 0

    def remove_listener(self, token, key, callback, user):
        queue = self.queues[token]
        if key != 0x6171726e or (callback, user) not in queue.listeners:
            return INVALID_PROPERTY
        if len(queue.listeners) == 1:
            status = self.audio.AudioQueueRemovePropertyListener(queue.host, key, self.property_callback, token)
            if status:
                return status
        del queue.listeners[(callback, user)]
        return 0

    def get_time(self, token, timeline, output, _discontinuity):
        if timeline or not output:
            return INVALID
        self.require_output(output, AUDIO_TIMESTAMP_SIZE)
        stamp = ct.create_string_buffer(AUDIO_TIMESTAMP_SIZE)
        status = self.audio.AudioQueueGetCurrentTime(self.queues[token].host, None, stamp, None)
        if not status:
            self.cpu.mem_write(output, stamp.raw)
        return status

    def notify(self, notice):
        # Native callback threads notify the emulator scheduler through the socketpair.
        self.notices.put(notice)
        try:
            self.writer.send(b'\0')
        except OSError:
            pass

    def notify_buffer(self, token, _host_queue, host_buffer):
        queue = self.queues.get(token)
        if queue is not None:
            self.notify((token, queue.generation, 0, host_buffer))

    def notify_property(self, token, _host_queue, key):
        with self.notice_lock:
            if token in self.property_notices:
                return
            self.property_notices.add(token)
        self.notify((token, 0, key, 0))

    def deliver(self):
        try:
            while self.reader.recv(4096):
                pass
        except BlockingIOError:
            pass
        while True:
            try:
                token, generation, key, host = self.notices.get_nowait()
            except Empty:
                break
            if key:
                with self.notice_lock:
                    self.property_notices.discard(token)
            queue = self.queues.get(token)
            if queue is None:
                continue
            if key:
                for callback, user in queue.listeners:
                    event = Callback(token, generation, callback, user, key, True)
                    if event not in self.property_callbacks:
                        self.property_callbacks.add(event)
                        self.backlog.append(event)
            elif queue.generation == generation:
                for address, buffer in queue.buffers.items():
                    if buffer.host == host and buffer.state == QUEUED:
                        buffer.state = CALLBACK_PENDING
                        self.backlog.append(Callback(token, generation, queue.callback, queue.user, address))
                        if self.runtime.trace:
                            stamp = ct.create_string_buffer(AUDIO_TIMESTAMP_SIZE)
                            if not self.audio.AudioQueueGetCurrentTime(queue.host, None, stamp, None):
                                sample, = struct.unpack_from('<d', stamp.raw)
                                self.runtime.log(f'macOS AudioQueue sample clock {sample:.0f}')
                        break
        for _ in range(len(self.backlog)):
            event = self.backlog.popleft()
            queue = self.queues.get(event.token)
            if queue is None or queue.port not in self.runtime.receive_rights:
                self.property_callbacks.discard(event)
                continue
            identifier = self.next_identifier()
            if self.runtime.post_mach_notification(queue.port, AUDIO_EVENT, struct.pack('<I', identifier)):
                self.events[identifier] = event
            else:
                self.backlog.append(event)

    def dispatch(self, cpu, address, size, data):
        if cpu.reg_read(UC_ARM_REG_R2) != 28:
            return
        message = cpu.reg_read(UC_ARM_REG_R1)
        try:
            port, _, identifier, token = struct.unpack('<IIiI', cpu.mem_read(message + 12, 16))
        except UcError:
            return
        if identifier != AUDIO_EVENT or token not in self.events:
            return
        event = self.events[token]
        queue = self.queues.get(event.token)
        if queue is None or queue.port != port:
            return
        del self.events[token]
        if event.property_change:
            self.property_callbacks.discard(event)
            if (event.procedure, event.user) not in queue.listeners:
                return
        else:
            buffer = queue.buffers.get(event.argument)
            if event.generation != queue.generation or buffer is None or buffer.state != CALLBACK_PENDING:
                return
            buffer.state = AVAILABLE
        for register, value in zip(ARM_ARGS, (event.user, event.token, event.argument)):
            cpu.reg_write(register, value)
        cpu.reg_write(UC_ARM_REG_PC, event.procedure)

    def close(self):
        for token in tuple(self.queues):
            self.audio.AudioQueueStop(self.queues[token].host, 1)
            status = self.dispose(token, 1)
            if status:
                self.runtime.log(f'macOS AudioQueue cleanup returned {status}')
        self.reader.close()
        self.writer.close()
