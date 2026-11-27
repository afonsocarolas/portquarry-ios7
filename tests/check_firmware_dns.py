"""Verify the original ARM iOS 5 libSystem resolver with a real DNS lookup."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from emulate import Emulator
from macho import read_image


if __name__ == '__main__':
    firmware, image = map(Path, sys.argv[1:3])
    status = Emulator(root=firmware, network=True, trace='--trace' in sys.argv, timeout=15).run(
        read_image(image), read_image(firmware / 'usr/lib/dyld'),
        ['/usr/bin/dns-probe', sys.argv[3]], 10_000_000,
    )
    assert status == 0, f'ARM guest DNS probe exited with {status}'
