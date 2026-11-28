"""Publish device state to standalone UIKit's original status bar server."""
import struct
import time

from firmware_profile import IOS5, IOS6


STATUS_BAR_SERVICE = b'com.apple.UIKit.statusbarserver'
STATUS_BAR_POST_DATA = 33001
STATUS_BAR_GET_DATA = 33011
STATUS_BAR_LAYOUT = {
    IOS5: (2064, 0x17, 0x664, None),
    IOS6: (1964, 0x18, 0x600, 0x608),
}


class GuestStatusBar:
    def __init__(self, firmware, battery):
        self.layout = STATUS_BAR_LAYOUT[firmware]
        self.battery = battery
        self.port = None
        self.deadline = None

    def record(self, now):
        size, clock_offset, battery_offset, battery_detail_offset = self.layout
        data = bytearray(size)
        data[0] = 1  # Time
        data[6] = 1  # Battery
        clock = time.strftime('%I:%M', time.localtime(now)).lstrip('0').encode('ascii')
        data[clock_offset:clock_offset + len(clock)] = clock
        power = self.battery.registry_properties()
        visual_state = 1 if power[b'IsCharging'] else 2 if power[b'ExternalConnected'] else 0
        struct.pack_into('<II', data, battery_offset, self.battery.level, visual_state)
        if self.battery.show_percentage:
            data[7] = 1  # Battery percentage
            if battery_detail_offset is not None:
                # iOS 5 formats the capacity itself. iOS 6 uses the publisher's battery detail string.
                detail = f'{self.battery.level}%'.encode('ascii')
                data[battery_detail_offset:battery_detail_offset + len(detail)] = detail
        return bytes(data)
