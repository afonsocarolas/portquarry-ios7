"""Verify native ARM Security.framework trust outcomes with an isolated CA."""
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from emulate import Emulator
from guest_trust import firmware_anchors, read_trust_anchor
from macho import read_image


def openssl(folder, *args):
    result = subprocess.run(['/usr/bin/openssl', *args], cwd=folder, capture_output=True, check=False)
    if result.returncode:
        raise RuntimeError(result.stderr.decode())
    return result.stdout


def create_chain(folder):
    openssl(folder, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2', '-sha256',
            '-subj', '/CN=PortQuarry Test CA', '-keyout', 'ca.key', '-out', 'ca.pem',
            '-addext', 'basicConstraints=critical,CA:TRUE', '-addext', 'keyUsage=critical,keyCertSign,cRLSign')
    openssl(folder, 'req', '-new', '-newkey', 'rsa:2048', '-nodes',
            '-subj', '/CN=localhost', '-keyout', 'leaf.key', '-out', 'leaf.csr')
    (folder / 'leaf.conf').write_text(
        'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n'
        'extendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost\n',
    )
    openssl(folder, 'x509', '-req', '-in', 'leaf.csr', '-CA', 'ca.pem', '-CAkey', 'ca.key',
            '-CAcreateserial', '-days', '1', '-sha256', '-extfile', 'leaf.conf', '-out', 'leaf.pem')
    return read_trust_anchor(folder / 'leaf.pem')[0], read_trust_anchor(folder / 'ca.pem')[0]


def main(firmware, probe):
    assert len(firmware_anchors(firmware / 'usr/libexec/securityd')) == 183
    image, dyld = read_image(probe), read_image(firmware / 'usr/lib/dyld')
    with tempfile.TemporaryDirectory() as directory:
        leaf, root = create_chain(Path(directory))
    variants = (
        ('trusted issuer and matching hostname', (root,), 'localhost', 4),
        ('trusted issuer and wrong hostname', (root,), 'wrong.test', 6),
        ('unknown issuer', (), 'localhost', 6),
    )
    for desc, anchors, hostname, result in variants:
        argv = ['/usr/bin/trust-probe', leaf.hex(), hostname, str(result)]
        status = Emulator(root=firmware, network=True, trust_anchors=anchors, timeout=12,
                          trace='--trace' in sys.argv).run(image, dyld, argv, 10_000_000)
        assert status == 0, f'ARM guest trust probe failed for {desc} with exit {status}'


if __name__ == '__main__':
    main(*(Path(argument) for argument in sys.argv[1:3]))
