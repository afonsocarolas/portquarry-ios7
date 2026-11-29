"""Check the stock ARMv7 UIKit status server message without firmware."""
import struct
import sys
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from emulate import Emulator, MACH_SEND, MSG_HEADER
from firmware_profile import IOS5, IOS6
from guest_power import Battery
from guest_status_bar import GuestStatusBar


class FixedClock:
    wall = 3 * 3600 + 58 * 60 + 50
    ticks = 1000.0
    strftime = staticmethod(time.strftime)

    def time(self):
        return self.wall

    def monotonic(self):
        return self.ticks

    @staticmethod
    def localtime(now):
        return time.gmtime(now + 9 * 3600)

    def advance(self, seconds):
        self.wall += seconds
        self.ticks += seconds


def check_status_bar(firmware, layout):
    size, clock_offset, battery_offset, battery_detail_offset = layout

    def expected_record(clock, level, state, *, percentage=False):
        record = bytearray(size)
        record[0] = record[6] = 1
        record[7] = percentage
        record[clock_offset:clock_offset + len(clock)] = clock
        struct.pack_into('<III', record, battery_offset, level, state, 0)
        if percentage and battery_detail_offset is not None:
            detail = b'%d%%\0' % level
            record[battery_detail_offset:battery_detail_offset + len(detail)] = detail
        return record

    clock = FixedClock()
    battery = Battery(73, 'charging', show_percentage=True)
    runtime = Emulator(battery=battery)
    runtime.status_bar = GuestStatusBar(firmware, battery)
    service = b'com.apple.UIKit.statusbarserver'
    server, other, reply = (runtime.allocate_receive_right() for _ in range(3))
    runtime.bootstrap_services[service] = server
    runtime.send_rights[server] = runtime.send_rights[other] = 1
    port = runtime.receive_rights[server]

    def request(destination, message=33011, body=b'', *, synchronous=True):
        bits, local = (0x1513, reply) if synchronous else (0x13, 0)
        packet = MSG_HEADER.pack(bits, MSG_HEADER.size + len(body), destination, local, 0, message) + body
        assert runtime.send_mach_message(packet, MACH_SEND) == 0

    def check_request(destination, message=33011, body=b'', *, synchronous=True):
        _, packet, kernel = runtime.receive_rights[destination].messages.popleft()
        bits, length, reply_name, local, voucher, identifier = MSG_HEADER.unpack_from(packet)
        assert not kernel and (bits, length, local, voucher, identifier) == (
            0x1112 if synchronous else 0x1100, MSG_HEADER.size + len(body), destination, 0, message)
        assert (runtime.send_once[reply_name] == reply if synchronous else reply_name == 0)
        assert packet[MSG_HEADER.size:] == body

    def check_post(expected):
        _, packet, kernel = port.messages.popleft()
        assert not kernel and MSG_HEADER.unpack_from(packet) == (0x80001100, 56, 0, server, 0, 33001)
        count, address, length, deallocate, copy, padding, kind, ndr, amount, actions = struct.unpack_from(
            '<III4B8sIi', packet, MSG_HEADER.size)
        assert (count, length, deallocate, copy, padding, kind, ndr, amount, actions) == (
            1, size, 1, 1, 0, 1, b'\0\0\0\0\1\0\0\0', size, 0)
        assert address and bytes(runtime.cpu.mem_read(address, size)) == expected

    with patch('emulate.time', clock), patch('emulate.guest_clock', clock), patch('guest_status_bar.time', clock):
        for level, state, visual in ((0, 'unplugged', 0), (40, 'plugged', 2), (100, 'charging', 2)):
            assert GuestStatusBar(firmware, Battery(level, state)).record(clock.wall) == (
                expected_record(b'12:58', level, visual))
            assert GuestStatusBar(firmware, Battery(level, state, show_percentage=True)).record(clock.wall) == (
                expected_record(b'12:58', level, visual, percentage=True))

        request(other)
        check_request(other)
        request(server, 33012)
        request(server, body=b'\x01\0\0\0')
        request(server, synchronous=False)
        check_request(server, 33012)
        check_request(server, body=b'\x01\0\0\0')
        check_request(server, synchronous=False)
        assert not port.messages and runtime.status_bar.deadline is None

        request(server)
        check_post(expected_record(b'12:58', 73, 1, percentage=True))
        check_request(server)
        request(server)
        check_request(server)
        assert not port.messages and runtime.thread_deadlines() == [1010.0]

        clock.advance(9)
        runtime.refresh_status_bar()
        assert not port.messages
        clock.advance(1)
        runtime.refresh_status_bar()
        check_post(expected_record(b'12:59', 73, 1, percentage=True))
        assert not port.messages and runtime.thread_deadlines() == [1070.0]
        clock.advance(60)
        runtime.refresh_status_bar()
        check_post(expected_record(b'1:00', 73, 1, percentage=True))


check_status_bar(IOS5, (2064, 0x17, 0x664, None))
check_status_bar(IOS6, (1964, 0x18, 0x600, 0x608))
print('PASS: iOS 5 and iOS 6 UIKit status layouts, Mach delivery order, and local clock refresh')
