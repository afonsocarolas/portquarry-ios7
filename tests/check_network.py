"""Exercise the guest ARM probe against controlled host services."""
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from emulate import Emulator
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


def answer_tcp(sock, request_received):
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
        request_received.set()
        time.sleep(0.05)  # Force the ARM read to wait in the scheduler.
        connection.sendall(b'HTTP/1.0 200 OK\r\nContent-Length: 2\r\n\r\nOK')


def answer_udp(sock):
    request, peer = sock.recvfrom(512)
    assert request == b'ping', request
    time.sleep(0.05)  # Force ARM select to wait for a host packet.
    sock.sendto(b'pong', peer)


def main(path):
    image = read_image(path)
    assert Emulator().run(image, None, [str(path), '0', '0', '0'], 2_000_000) == 0
    with ExitStack() as stack:
        tcp4 = stack.enter_context(listener(socket.AF_INET, socket.SOCK_STREAM, '127.0.0.1'))
        udp4 = stack.enter_context(listener(socket.AF_INET, socket.SOCK_DGRAM, '127.0.0.1'))
        tcp6 = None
        if socket.has_ipv6:
            tcp6 = stack.enter_context(listener(socket.AF_INET6, socket.SOCK_STREAM, '::1'))
        workers = stack.enter_context(ThreadPoolExecutor(max_workers=3))
        seen_tcp = threading.Event()
        futures = [workers.submit(answer_tcp, tcp4, seen_tcp), workers.submit(answer_udp, udp4)]
        if tcp6 is not None:
            futures.append(workers.submit(answer_tcp, tcp6, threading.Event()))
        ports = [sock.getsockname()[1] if sock else 0 for sock in (tcp4, tcp6, udp4)]
        result = Emulator(network=True, trace='--trace' in sys.argv).run(
            image, None, [str(path), *map(str, ports)], 2_000_000,
        )
        assert result == 0, f'ARM guest network probe exited with {result}'
        for future in futures:
            future.result()
    print('PASS: ARM guest TCP HTTP, UDP echo, IPv4/IPv6, kqueue, and select')


if __name__ == '__main__':
    main(Path(sys.argv[1]))
