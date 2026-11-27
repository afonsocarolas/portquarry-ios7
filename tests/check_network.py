"""Exercise the guest ARM probe against controlled host services."""
import errno
import socket
import struct
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from emulate import Emulator
from guest_dns import DNS_PATH
from guest_socket import AF_INET, AF_LOCAL
from macho import read_image


def listener(family, kind, host):
    sock = socket.socket(family, kind)
    try:
        sock.settimeout(4)
        sock.bind((host, 0))
        if kind == socket.SOCK_STREAM:
            sock.listen()
    except OSError:
        sock.close()
        raise
    return sock


def answer_tcp(sock):
    connection, _ = sock.accept()
    with connection:
        connection.settimeout(4)
        request = bytearray()
        while not request.endswith(b'\r\n\r\n'):
            chunk = connection.recv(512)
            assert chunk, request
            request.extend(chunk)
            assert len(request) < 2048, request
        assert request == b'GET /portquarry HTTP/1.0\r\n\r\n', request
        time.sleep(0.05)  # Force the ARM read to wait in the scheduler.
        connection.sendall(b'HTTP/1.0 200 OK\r\nContent-Length: 2\r\n\r\nOK')


def answer_udp(sock):
    request, peer = sock.recvfrom(512)
    assert request == b'ping', request
    time.sleep(0.05)  # Force ARM select to wait for a host packet.
    sock.sendto(b'pong', peer)


def check_wifi_power():
    guest = Emulator(network=True)
    guest.wifi = SimpleNamespace(powered=True)
    address = 0x1000
    guest.cpu.mem_map(address, 0x1000)
    resolver = bytes((len(DNS_PATH) + 3, AF_LOCAL)) + DNS_PATH + b'\0'
    guest.cpu.mem_write(address, resolver)
    try:
        internet, failed = guest.bsd(97, (AF_INET, 1, 0))
        assert not failed
        dns, failed = guest.bsd(97, (AF_LOCAL, 1, 0))
        assert not failed and guest.socket_connect(dns, address, len(resolver)) == (0, False)
        assert guest.socket_pair(AF_LOCAL, 1, 0, address + 128) == (0, False)
        left, right = struct.unpack('<2I', guest.cpu.mem_read(address + 128, 8))

        guest.wifi.powered = False
        guest.disconnect_guest_network()
        assert internet not in guest.files and dns not in guest.files
        assert left in guest.files and right in guest.files
        assert guest.bsd(97, (AF_INET, 1, 0)) == (errno.ENETDOWN, True)
        offline_dns, failed = guest.bsd(97, (AF_LOCAL, 1, 0))
        assert not failed and guest.socket_connect(offline_dns, address, len(resolver)) == (errno.ENETDOWN, True)

        guest.wifi.powered = True
        assert guest.socket_connect(offline_dns, address, len(resolver)) == (0, False)
        assert guest.bsd(97, (AF_INET, 1, 0))[1] is False
    finally:
        for fd in tuple(guest.files):
            if fd >= 3:
                guest.close_fd(fd)
    print('PASS: switching virtual Wi-Fi off drops routed IP and DNS sockets and preserves local IPC')


def main(path):
    image = read_image(path)
    offline = Emulator().run(image, None, [str(path), '0', '0', '0', '0'], 2_000_000)
    assert offline == 0, f'ARM guest offline socket probe exited with {offline}'
    with ExitStack() as stack:
        tcp4 = stack.enter_context(listener(socket.AF_INET, socket.SOCK_STREAM, '127.0.0.1'))
        udp4 = stack.enter_context(listener(socket.AF_INET, socket.SOCK_DGRAM, '127.0.0.1'))
        tcp6, udp6 = None, None
        if socket.has_ipv6:
            tcp6 = stack.enter_context(listener(socket.AF_INET6, socket.SOCK_STREAM, '::1'))
            udp6 = stack.enter_context(listener(socket.AF_INET6, socket.SOCK_DGRAM, '::1'))
        workers = stack.enter_context(ThreadPoolExecutor(max_workers=4))
        futures = [workers.submit(answer_tcp, tcp4), workers.submit(answer_udp, udp4)]
        if tcp6 is not None:
            futures.extend((workers.submit(answer_tcp, tcp6), workers.submit(answer_udp, udp6)))
        ports = [sock.getsockname()[1] if sock else 0 for sock in (tcp4, tcp6, udp4, udp6)]
        result = Emulator(network=True, trace='--trace' in sys.argv).run(
            image, None, [str(path), *map(str, ports)], 2_000_000,
        )
        assert result == 0, f'ARM guest network probe exited with {result}'
        for future in futures:
            future.result()
    print('PASS: ARM guest TCP HTTP, UDP echo, IPv4/IPv6, bind/accept, kqueue, and select')


if __name__ == '__main__':
    main(Path(sys.argv[1]))
    check_wifi_power()
