"""Answer the system-sound calls of an iOS 6 guest at once.

Key clicks and alert sounds go through AudioToolbox's System Sound Services to the audio
daemon. There is none here, and the original client tries to reach it for about eight seconds
before each sound gives up: every key of the Calculator, every character typed. The calls
return immediately instead; games play their sound through OpenAL and audio queues, which do
not come this way.
"""
import os
import struct

from unicorn import UC_HOOK_CODE, UcError
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1

from guest_symbols import CacheSymbols

UNSPECIFIED_ERROR = 0xfffffa24  # kAudioServicesSystemSoundUnspecifiedError, -1500
SILENT = ('_AudioServicesPlaySystemSound', '_AudioServicesPlayAlertSound', '_AudioServicesPlaySoundWithBehavior',
          '_AudioServicesPlaySystemSoundWithVibration', '_AudioServicesStartSystemSound', '_AudioServicesStopSystemSound',
          '_AudioServicesDisposeSystemSoundID', '_AudioServicesAddSystemSoundCompletion',
          '_AudioServicesRemoveSystemSoundCompletion')
FAILING = ('_AudioServicesCreateSystemSoundID', '_AudioServicesCreateSystemSoundIDWithPath', '_AudioServicesGetProperty',
           '_AudioServicesGetPropertyInfo', '_AudioServicesSetProperty')


def install_system_sounds(runtime, cache_path):
    """Call before the guest starts, and only for the verified original 10A403 cache."""
    if os.environ.get('PQ_NO_SYSTEM_SOUND_STUBS'):
        return
    symbols = CacheSymbols(cache_path)
    try:
        addresses = {name: symbols.address('AudioToolbox', name) & ~1 for name in SILENT + FAILING}
    finally:
        symbols.close()
    cpu = runtime.cpu

    def leave(cpu, result):
        cpu.reg_write(UC_ARM_REG_R0, result)
        cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))

    def silent(cpu, _address, _size, _data):
        leave(cpu, 0)

    def create(cpu, _address, _size, _data):
        try:
            cpu.mem_write(cpu.reg_read(UC_ARM_REG_R1), struct.pack('<I', 0))  # no sound to play or dispose of
        except UcError:
            pass
        leave(cpu, UNSPECIFIED_ERROR)

    def failing(cpu, _address, _size, _data):
        leave(cpu, UNSPECIFIED_ERROR)

    for name in SILENT:
        cpu.hook_add(UC_HOOK_CODE, silent, begin=addresses[name], end=addresses[name])
    for name in FAILING:
        handler = create if 'Create' in name else failing
        cpu.hook_add(UC_HOOK_CODE, handler, begin=addresses[name], end=addresses[name])
