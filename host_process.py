"""Launch PortQuarry entry points from source or the macOS application."""
import sys
from pathlib import Path


def portquarry_command(entry, *args):
    if getattr(sys, 'frozen', False):
        return [sys.executable, f'--{entry}', *args]
    source = Path(__file__).with_name(entry.replace('-', '_') + '.py')
    return [sys.executable, str(source), *args]
