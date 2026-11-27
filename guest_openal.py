"""Translate bounded iOS 6 OpenAL playback to the macOS output device."""

import ctypes as ct
import struct

from unicorn import UC_HOOK_CODE, UcError
from unicorn.arm_const import (
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
    UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP,
)


ARM_ARGS = (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)
INT, UINT, POINTER = ct.c_int, ct.c_uint, ct.c_void_p
IDS = ct.POINTER(UINT)
INVALID_VALUE = 0xa003
INVALID_OPERATION = 0xa004
OUT_OF_MEMORY = 0xa005
SOURCE_STATE = 0x1010
PLAYING = 0x1012
BUFFER_DATA_STATIC = 0x3443f628
MAX_OBJECTS = 1024
MAX_BUFFER_BYTES = 16 * 1024 * 1024
MAX_AUDIO_BYTES = 64 * 1024 * 1024
PCM_FRAME_BYTES = {0x1100: 1, 0x1101: 2, 0x1102: 2, 0x1103: 4}

# Original iPhone3,1 10A403 shared-cache entry points; the caller verifies the cache.
DIRECT_CALLS = (
    (0x3443cba0, 'alSourcePause', (UINT,)),
    (0x3443cc8c, 'alSourceRewind', (UINT,)),
    (0x3443a20c, 'alSourceStop', (UINT,)),
    (0x3443afa0, 'alSourcei', (UINT, INT, INT)),
)
OBJECT_CALLS = (
    (0x34437794, 'alGenBuffers', True),
    (0x34439fec, 'alGenSources', True),
    (0x34437dd0, 'alDeleteBuffers', False),
    (0x3443a108, 'alDeleteSources', False),
)
QUEUE_CALLS = (
    (0x3443ce78, 'alSourceQueueBuffers', False),
    (0x3443d2a0, 'alSourceUnqueueBuffers', True),
)


class GuestOpenAL:
    def __init__(self, runtime):
        self.runtime = runtime
        self.cpu = runtime.cpu
        self.al = ct.CDLL('/System/Library/Frameworks/OpenAL.framework/OpenAL')
        self.device = None
        self.context = None
        self.current = False
        self.error = 0
        self.buffer_sizes = {}
        self.sources = set()
        self.bind('alcOpenDevice', (ct.c_char_p,), POINTER)
        self.bind('alcCloseDevice', (POINTER,), ct.c_byte)
        self.bind('alcCreateContext', (POINTER, POINTER), POINTER)
        self.bind('alcDestroyContext', (POINTER,))
        self.bind('alcMakeContextCurrent', (POINTER,), ct.c_byte)
        self.bind('alBufferData', (UINT, INT, POINTER, INT, INT))
        self.bind('alGetSourcei', (UINT, INT, ct.POINTER(INT)))
        self.bind('alGetError', (), INT)
        self.bind('alIsBuffer', (UINT,), ct.c_byte)
        self.bind('alIsSource', (UINT,), ct.c_byte)
        self.bind('alSourcePlay', (UINT,))
        self.bind('alSourcef', (UINT, INT, ct.c_float))
        for address, count, invoke in (
            (0x344346b4, 1, self.open_device),
            (0x34434988, 1, self.close_device),
            (0x34434c3c, 2, self.create_context),
            (0x34435120, 1, self.destroy_context),
            (0x3443398c, 1, self.make_current),
            (0x34435548, 2, self.get_proc),
            (0x34434fb4, 0, lambda: 2 if self.current else 0),
            (0x34434fe8, 1, lambda context: int(context == 2 and bool(self.context))),
            (0x34437750, 0, self.get_error),
        ):
            self.hook(address, count, invoke, needs_context=False)
        for address, count, invoke in (
            (BUFFER_DATA_STATIC, 5, self.buffer_data),
            (0x344383f4, 5, self.buffer_data),
            (0x3443c548, 3, self.get_source),
            (0x344381f4, 1, self.al.alIsBuffer),
            (0x3443a2f8, 1, self.al.alIsSource),
            (0x3443cab4, 1, self.play),
            (0x3443a368, 3, self.source_float),
        ):
            self.hook(address, count, invoke)
        for address, symbol, parameters in DIRECT_CALLS:
            function = self.bind(symbol, parameters)
            self.hook(address, len(parameters), function)
        for address, symbol, output in OBJECT_CALLS:
            function = self.bind(symbol, (INT, IDS))
            self.hook(address, 2, lambda count, pointer, fn=function, out=output, name=symbol:
                      self.objects(name, fn, out, count, pointer))
        for address, symbol, output in QUEUE_CALLS:
            function = self.bind(symbol, (UINT, INT, IDS))
            self.hook(address, 3, lambda source, count, pointer, fn=function, out=output, name=symbol:
                      self.objects(name, fn, out, count, pointer, source))

    def bind(self, name, arguments, result=None):
        function = getattr(self.al, name)
        function.argtypes, function.restype = arguments, result
        return function

    def hook(self, address, count, invoke, *, needs_context=True):
        def call(cpu, address, size, data):
            result = 0
            if needs_context and not self.current:
                self.reject(INVALID_OPERATION)
            else:
                try:
                    words = [cpu.reg_read(reg) for reg in ARM_ARGS[:count]]
                    if count > len(ARM_ARGS):
                        stack = cpu.reg_read(UC_ARM_REG_SP)
                        words.append(struct.unpack('<I', cpu.mem_read(stack, 4))[0])
                    result = invoke(*words)
                except (OSError, UcError):
                    self.reject(INVALID_VALUE)
            cpu.reg_write(UC_ARM_REG_R0, result or 0)
            cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))

        self.cpu.hook_add(UC_HOOK_CODE, call, begin=address, end=address)

    def reject(self, error):
        if not self.error:
            self.error = error

    def open_device(self, name):
        if self.device or (name and self.runtime.cstring(name)):
            return 0
        self.device = self.al.alcOpenDevice(None)
        if self.device:
            self.runtime.log('opened the macOS output device for guest OpenAL')
        return bool(self.device)

    def close_device(self, device):
        if device != 1 or not self.device or self.context or not self.al.alcCloseDevice(self.device):
            return 0
        self.device = None
        return 1

    def create_context(self, device, attributes):
        if (device != 1 or not self.device or self.context
                or attributes and self.cpu.mem_read(attributes, 4) != bytes(4)):
            return 0
        self.context = self.al.alcCreateContext(self.device, None)
        return 2 if self.context else 0

    def make_current(self, context):
        if context and (context != 2 or not self.context):
            return 0
        result = self.al.alcMakeContextCurrent(self.context if context else None)
        if result:
            self.current = bool(context)
        return result

    def destroy_context(self, context):
        if context == 2 and self.context:
            if self.current:
                self.make_current(0)
            self.al.alcDestroyContext(self.context)
            self.context = None
            self.buffer_sizes.clear()
            self.sources.clear()

    def get_proc(self, device, address):
        if (device == 0 or device == 1 and self.device) and self.runtime.cstring(address) == 'alBufferDataStatic':
            return BUFFER_DATA_STATIC
        return 0

    def get_error(self):
        error, self.error = self.error, 0
        return error or (self.al.alGetError() if self.current else 0)

    def objects(self, name, fn, output, count, pointer, source=None):
        if not count:
            return
        if count > MAX_OBJECTS or not pointer:
            self.reject(INVALID_VALUE)
            return
        if ((name == 'alGenBuffers' and len(self.buffer_sizes) + count > MAX_OBJECTS)
                or (name == 'alGenSources' and len(self.sources) + count > MAX_OBJECTS)):
            self.reject(OUT_OF_MEMORY)
            return
        current = bytes(self.cpu.mem_read(pointer, count * 4))
        values = (UINT * count)() if output else (UINT * count).from_buffer_copy(current)
        deleting = name in ('alDeleteBuffers', 'alDeleteSources')
        if deleting:
            self.reject(self.al.alGetError())
        if source is None:
            fn(count, values)
        else:
            fn(source, count, values)
        if output:
            self.cpu.mem_write(pointer, bytes(values))
        if name == 'alGenBuffers':
            self.buffer_sizes.update((value, 0) for value in values if value)
        elif name == 'alGenSources':
            self.sources.update(value for value in values if value)
        elif deleting:
            error = self.al.alGetError()
            self.reject(error)
            if not error:
                if name == 'alDeleteBuffers':
                    for value in values:
                        self.buffer_sizes.pop(value, None)
                else:
                    self.sources.difference_update(values)

    def buffer_data(self, buffer, format, pointer, size, rate):
        frame_bytes = PCM_FRAME_BYTES.get(format)
        if not frame_bytes or size > MAX_BUFFER_BYTES or size % frame_bytes or not 8000 <= rate <= 96000:
            self.reject(INVALID_VALUE)
            return
        if buffer not in self.buffer_sizes:
            self.reject(0xa001)  # AL_INVALID_NAME
            return
        if sum(self.buffer_sizes.values()) - self.buffer_sizes.get(buffer, 0) + size > MAX_AUDIO_BYTES:
            self.reject(OUT_OF_MEMORY)
            return
        samples = bytes(self.cpu.mem_read(pointer, size)) if size else b''
        # Host OpenAL copies samples. The original Apple extension would retain the guest pointer.
        self.reject(self.al.alGetError())
        self.al.alBufferData(buffer, format, samples, size, rate)
        error = self.al.alGetError()
        self.reject(error)
        if not error:
            self.buffer_sizes[buffer] = size
            self.runtime.log(f'guest OpenAL uploaded {size} PCM bytes at {rate} Hz')

    def get_source(self, source, name, pointer):
        self.cpu.mem_read(pointer, 4)
        value = INT()
        self.al.alGetSourcei(source, name, ct.byref(value))
        self.cpu.mem_write(pointer, struct.pack('<i', value.value))

    def source_float(self, source, name, bits):
        self.al.alSourcef(source, name, struct.unpack('<f', struct.pack('<I', bits))[0])

    def play(self, source):
        self.al.alSourcePlay(source)
        value = INT()
        self.al.alGetSourcei(source, SOURCE_STATE, ct.byref(value))
        if value.value == PLAYING:
            self.runtime.log(f'guest OpenAL source {source} is playing through the macOS output device')

    def close(self):
        self.destroy_context(2)
        self.close_device(1)
