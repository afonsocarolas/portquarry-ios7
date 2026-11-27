# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4", "pycryptodome==3.23.0"]
# ///
"""Entry point for the standalone PortQuarry application."""
import os
import sys
from pathlib import Path


def package_check():
    import tkinter as tk

    from Crypto.Cipher import AES
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM
    from unicorn.arm_const import UC_ARM_REG_R0

    cpu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    cpu.mem_map(0x1000, 4096)
    cpu.mem_write(0x1000, bytes.fromhex('2a00a0e3'))  # mov r0, #42
    cpu.emu_start(0x1000, 0x1004)
    if cpu.reg_read(UC_ARM_REG_R0) != 42:
        raise RuntimeError('the bundled ARM engine did not execute the test instruction')
    if AES.new(bytes(16), AES.MODE_ECB).encrypt(bytes(16)).hex() != '66e94bd4ef8a2c3b884cfa59ca342b2e':
        raise RuntimeError('the bundled firmware cryptography failed its test vector')
    print(f'PASS: bundled ARM execution, AES, and Tcl {tk.Tcl().eval("info patchlevel")}')


def main():
    if len(sys.argv) == 1:
        if getattr(sys, 'frozen', False):
            launcher = Path(sys.executable).with_name('PortQuarryLauncher')
            os.execv(launcher, [str(launcher)])
        sys.argv.append('--help')

    command = sys.argv.pop(1)
    if command == '--window':
        import window

        return window.main()
    if command == '--system-app':
        import system_app

        return system_app.main()
    if command == '--emulate':
        import emulate

        return emulate.main()
    if command == '--prepare-firmware':
        import prepare_firmware

        return prepare_firmware.main()
    if command == '--package-check' and len(sys.argv) == 1:
        return package_check()
    if command in ('-h', '--help'):
        print('Open PortQuarry.app to choose a firmware image and an app.')
        print('Commands: --window, --system-app, --emulate, --prepare-firmware, --package-check')
        return 0
    raise SystemExit(f'Unknown PortQuarry command {command}')


if __name__ == '__main__':
    sys.exit(main())
