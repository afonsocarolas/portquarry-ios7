"""Verify socket options the guest's network stack depends on."""
import errno
import socket
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from guest_socket import AF_LOCAL, SO_NREAD, SOL_SOCKET, NetworkSocket  # noqa: E402


def main():
    host, peer = socket.socketpair()
    guest = NetworkSocket(AF_LOCAL, 1, backend=host)
    try:
        assert struct.unpack('<i', guest.option(SOL_SOCKET, SO_NREAD))[0] == 0
        peer.sendall(b'hello')
        assert struct.unpack('<i', guest.option(SOL_SOCKET, SO_NREAD))[0] == 5
        assert guest.backend.recv(2) == b'he'
        assert struct.unpack('<i', guest.option(SOL_SOCKET, SO_NREAD))[0] == 3
        try:
            guest.option(SOL_SOCKET, SO_NREAD, struct.pack('<i', 1))
        except OSError as error:
            assert error.errno == errno.ENOPROTOOPT
        else:
            raise AssertionError('SO_NREAD was accepted as a setting')
    finally:
        guest.close()
        peer.close()
    print('PASS: a guest socket reports the bytes waiting to be read')


if __name__ == '__main__':
    main()
