# /// script
# dependencies = ["capstone"]
# ///
"""Summarize shadow reports: unimplemented instructions and mismatching blocks."""
import collections
import glob
import json
import sys

from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM, CS_MODE_THUMB

arm = Cs(CS_ARCH_ARM, CS_MODE_ARM)
thumb = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
NAMES = ([f'r{n}' for n in range(13)] + ['sp', 'lr', 'pc', 'cpsr', 'fpscr', 'tls_ro', 'tls_rw']
         + [f'd{n}' for n in range(32)])


def text(is_thumb, word):
    if is_thumb:
        data = word.to_bytes(2, 'little') if word < 0x10000 else (word >> 16).to_bytes(2, 'little') + (word & 0xffff).to_bytes(2, 'little')
        engine = thumb
    else:
        data, engine = word.to_bytes(4, 'little'), arm
    for inst in engine.disasm(data, 0):
        return f'{inst.mnemonic} {inst.op_str}'
    return '?'


totals = collections.Counter()
missing = collections.Counter()
examples = {}
reports = []
for path in glob.glob(sys.argv[1] + '/*.json'):
    data = json.load(open(path))
    for key in ('blocks', 'checked', 'skipped', 'mismatched', 'faults'):
        totals[key] += data[key]
    for is_thumb, word, count in data['unimplemented']:
        line = text(is_thumb, word)
        mnemonic = line.split()[0]
        missing[mnemonic] += count
        examples.setdefault(mnemonic, f'{"T" if is_thumb else "A"} {word:08x} {line}')
    reports.extend(data['reports'])
print(dict(totals))
print(f'unimplemented: {sum(missing.values())} blocks, {len(missing)} mnemonics')
for mnemonic, count in missing.most_common(int(sys.argv[2]) if len(sys.argv) > 2 else 40):
    print(f'  {count:9d} {examples[mnemonic]}')
limit = int(sys.argv[3]) if len(sys.argv) > 3 else 12
print(f'mismatching blocks reported: {len(reports)}')
for report in reports[:limit]:
    code = bytes.fromhex(report['code'])
    engine = thumb if report['thumb'] else arm
    print(f"--- {report['address']:08x} {'thumb' if report['thumb'] else 'arm'} cpsr={report['before'][16]:08x}")
    for inst in engine.disasm(code, report['address']):
        print(f'    {inst.address:08x} {inst.bytes.hex():10s} {inst.mnemonic} {inst.op_str}')
    used = ' '.join(f'{NAMES[n]}={report["before"][n]:x}' for n in range(16))
    print(f'    before: {used}')
    for entry in report['diff']:
        if entry[0] == 'm':
            print(f'    memory {entry[1]:08x}: reference {entry[2]:02x} interpreter {entry[3]:02x}')
        else:
            print(f'    {NAMES[entry[0]]}: reference {entry[1]:x} interpreter {entry[2]:x}')
